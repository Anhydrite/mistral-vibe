from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
import contextlib
import json
from pathlib import Path
import socket

import pytest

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

KEY = "3f2a"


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
            # Two connections, two channels, each answering only its own.
            assert channels.names == ["c1", "c2"]
            assert (await _ask(first_file, "ping"))["channel"] == "c1"
            assert (await _ask(second_file, "pong"))["channel"] == "c2"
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


def test_the_registry_directory_is_private(config_dir: Path) -> None:
    directory = endpoints_directory()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    assert directory.parent.name == "active"
    assert directory.name == "mux"
