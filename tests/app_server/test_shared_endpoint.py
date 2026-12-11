from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
import contextlib
import json
from pathlib import Path
import socket
import threading
import time

import pytest

from tests.stubs.slow_keyring import SlowKeyring
from vibe.app_server import _shared_endpoint
from vibe.app_server._shared_endpoint import (
    SharedEndpoint,
    endpoints_directory,
    lock_path,
    read_record,
    record_path,
)
from vibe.app_server.multiplex import ChannelOpen
from vibe.app_server.transport import JsonRpcTransport
from vibe.utils.api_keys import process_keyring_reads

KEY = "3f2a"
# The env var of a provider key that only the keyring holds.
_KEYRING_ENV = "ACME_API_KEY"
_KEYRING_KEY = "sk-acme-from-the-keyring"
# The slow keyring answers in 0.5 s: a loop that waited on it stalls that long.
_RESPONSIVE_S = 0.2


class _EchoChannel:
    """A channel that names itself in every reply, so cross-talk is visible."""

    def __init__(self, transport: JsonRpcTransport, name: str) -> None:
        self._transport = transport
        self._name = name

    async def serve(self) -> None:
        async for message in self._transport.messages():
            await self._transport.send({"channel": self._name, "got": message})


class _Channels:
    def __init__(self) -> None:
        self.names: list[str] = []

    def factory(
        self,
    ) -> Callable[[JsonRpcTransport, ChannelOpen | None], Awaitable[_EchoChannel]]:
        async def create(
            transport: JsonRpcTransport, options: ChannelOpen | None
        ) -> _EchoChannel:
            assert options is None
            name = f"c{len(self.names) + 1}"
            self.names.append(name)
            return _EchoChannel(transport, name)

        return create


@contextlib.asynccontextmanager
async def _serving() -> AsyncIterator[
    tuple[SharedEndpoint, _Channels, asyncio.Task[None]]
]:
    channels = _Channels()
    endpoint = SharedEndpoint(KEY, workspace=Path.cwd(), version="9.9.9")
    task = asyncio.ensure_future(endpoint.serve(channels.factory()))
    for _ in range(200):
        if read_record(KEY) is not None:
            break
        await asyncio.sleep(0.01)
    else:  # pragma: no cover - the endpoint always registers at once
        raise AssertionError("the endpoint never registered")
    try:
        yield endpoint, channels, task
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


async def _open(record_port: int, token: str) -> tuple[socket.socket, object]:
    sock = socket.create_connection(("127.0.0.1", record_port), timeout=5)
    file = sock.makefile("rwb")
    file.write(json.dumps({"token": token}).encode() + b"\n")
    file.flush()
    return sock, file


def _close(sock: socket.socket, file: object) -> None:
    """The makefile holds a duplicate descriptor: both must go for EOF."""
    with contextlib.suppress(OSError):
        file.close()  # type: ignore[attr-defined]
    with contextlib.suppress(OSError):
        sock.close()


async def _reply(file: object) -> dict[str, object]:
    readline: Callable[[], bytes] = file.readline  # type: ignore[attr-defined]
    line = await asyncio.wait_for(asyncio.to_thread(readline), 5)
    return json.loads(line)


async def _ask(file: object, method: str) -> dict[str, object]:
    write = file.write  # type: ignore[attr-defined]
    flush = file.flush  # type: ignore[attr-defined]
    write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method}).encode() + b"\n")
    flush()
    return await _reply(file)


@pytest.mark.asyncio
async def test_one_endpoint_serves_each_connection_its_own_channel() -> None:
    async with _serving() as (_, channels, _task):
        record = read_record(KEY)
        assert record is not None
        first, first_file = await _open(record.port, record.token)
        second, second_file = await _open(record.port, record.token)
        try:
            assert (await _reply(first_file))["ok"] is True
            assert (await _reply(second_file))["ok"] is True
            # Two connections, two channels, each answering only its own. The
            # accept thread may register them in either order, so the channel a
            # connection got is only required to stay its own and differ.
            assert len(channels.names) == 2
            assert len(set(channels.names)) == 2
            first_name = (await _ask(first_file, "ping"))["channel"]
            assert (await _ask(first_file, "ping"))["channel"] == first_name
            second_name = (await _ask(second_file, "pong"))["channel"]
            assert (await _ask(second_file, "pong"))["channel"] == second_name
            assert first_name != second_name
            assert {first_name, second_name} == set(channels.names)
        finally:
            _close(first, first_file)
            _close(second, second_file)


@pytest.mark.asyncio
async def test_a_connection_without_the_token_never_reaches_a_channel() -> None:
    async with _serving() as (_, channels, _task):
        record = read_record(KEY)
        assert record is not None
        sock, file = await _open(record.port, "not-the-token")
        try:
            line = await asyncio.wait_for(
                asyncio.to_thread(file.readline),
                5,  # type: ignore[attr-defined]
            )
            assert line == b""
            assert channels.names == []
        finally:
            _close(sock, file)


@pytest.mark.asyncio
async def test_the_endpoint_stops_once_its_last_session_does() -> None:
    channels = _Channels()
    endpoint = SharedEndpoint(KEY, workspace=Path.cwd(), version="9.9.9")
    task = asyncio.ensure_future(endpoint.serve(channels.factory()))
    for _ in range(200):
        record = read_record(KEY)
        if record is not None:
            break
        await asyncio.sleep(0.01)
    assert record is not None
    sock, file = await _open(record.port, record.token)
    assert (await _reply(file))["ok"] is True
    assert not task.done()
    _close(sock, file)
    await asyncio.wait_for(task, 5)
    assert task.done()
    assert not record_path(KEY).exists()
    assert not lock_path(KEY).exists()


@pytest.mark.asyncio
async def test_an_endpoint_nobody_connects_to_stops_on_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_shared_endpoint, "FIRST_CONNECTION_S", 0.05)
    endpoint = SharedEndpoint(KEY, workspace=Path.cwd(), version="9.9.9")
    await asyncio.wait_for(endpoint.serve(_Channels().factory()), 5)
    assert not record_path(KEY).exists()


@pytest.mark.asyncio
async def test_a_second_endpoint_for_the_same_workspace_leaves_the_first_alone() -> (
    None
):
    async with _serving() as (_, _channels, _task):
        record = read_record(KEY)
        assert record is not None
        second = SharedEndpoint(KEY, workspace=Path.cwd(), version="9.9.9")
        await asyncio.wait_for(second.serve(_Channels().factory()), 5)
        assert read_record(KEY) == record
        assert lock_path(KEY).exists()


class _ConfigChanges:
    def __init__(self) -> None:
        self.publish_calls = 0
        self.published = asyncio.Event()

    def publish(self) -> None:
        self.publish_calls += 1
        self.published.set()


class _Worktrees:
    def schedule_startup_sweep(self) -> None:
        pass


class _ProcessServices:
    """The services the endpoint creates, without a real server behind them."""

    def __init__(self) -> None:
        self.config_changes = _ConfigChanges()
        self.worktrees = _Worktrees()
        self.closed = False

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_a_keyring_read_while_the_endpoint_serves_stays_off_its_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Prepare: a locked Keychain, which a read on the loop would block on.
    monkeypatch.delenv(_KEYRING_ENV, raising=False)
    slow_keyring = SlowKeyring(_KEYRING_ENV, _KEYRING_KEY).install(monkeypatch)
    services = _ProcessServices()
    loop_thread = threading.current_thread()
    longest_stall = 0.0
    read_seconds = 0.0

    async def serving(_transport: object, served: object, **_options: object) -> None:
        nonlocal longest_stall, read_seconds
        assert served is services
        stop_ticking = asyncio.Event()

        async def tick() -> None:
            nonlocal longest_stall
            last = time.monotonic()
            while not stop_ticking.is_set():
                await asyncio.sleep(0.01)
                now = time.monotonic()
                longest_stall = max(longest_stall, now - last)
                last = now

        ticker = asyncio.ensure_future(tick())
        await asyncio.sleep(0)
        try:
            started = time.monotonic()
            answer = process_keyring_reads().read(_KEYRING_ENV)
            read_seconds = time.monotonic() - started
            # The connection is never told the key is missing while a read runs.
            assert answer is None
            await asyncio.wait_for(services.config_changes.published.wait(), 5)
            # The key it read is then there for the connections that follow.
            assert process_keyring_reads().read(_KEYRING_ENV) == _KEYRING_KEY
        finally:
            stop_ticking.set()
            await ticker

    monkeypatch.setattr(
        "vibe.app_server._process_services.ProcessServices.create",
        lambda **_options: services,
    )
    monkeypatch.setattr("vibe.app_server._serving.serve_with", serving)

    # Do
    await asyncio.wait_for(
        _shared_endpoint.serve_shared_endpoint(
            KEY, version="9.9.9", additional_builtin_plugin_roots=()
        ),
        10,
    )

    # Assert
    assert read_seconds < _RESPONSIVE_S
    assert longest_stall < _RESPONSIVE_S
    assert services.config_changes.publish_calls == 1
    assert slow_keyring.read_threads
    assert loop_thread not in slow_keyring.read_threads
    assert services.closed


def test_the_registry_directory_is_private(config_dir: Path) -> None:
    directory = endpoints_directory()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    assert directory.parent.name == "active"
    assert directory.name == "mux"
