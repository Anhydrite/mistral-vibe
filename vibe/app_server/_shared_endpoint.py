"""The endpoint that serves every terminal session of one workspace.

An app server started with ``--shared-endpoint KEY`` binds loopback TCP,
registers itself in ``$VIBE_HOME/active/mux/<KEY>.json`` under
``<KEY>.lock``, and serves one isolated harness per connection: a connection is
one terminal session, and the stdio protocol is the same on it. It exits once
its last connection closes, or if none ever arrives.

The client side (``vibe/cli-rust/src/server/shared.rs``) reads that record,
connects, and sends ``{"token": ...}`` on the first line before any JSON-RPC
frame. See ADR 0023.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import contextlib
import json
import logging
import os
from pathlib import Path
import secrets
import select
import socket
from typing import IO, TYPE_CHECKING

from pydantic import Field, StrictInt, StrictStr

from vibe.app_server._model import ProtocolModel
from vibe.core.paths._vibe_home import VIBE_HOME
from vibe.core.utils.file_lock import acquire_file_lock, release_file_lock
from vibe.utils.io import atomic_write_bytes
from vibe.utils.platform import PRIVATE_DIRECTORY_MODE

if TYPE_CHECKING:
    from vibe.app_server.multiplex import ChannelOpen, ChannelServer
    from vibe.app_server.transport import JsonRpcTransport

logger = logging.getLogger(__name__)

SHARED_ENDPOINTS = Path("active") / "mux"
# The longest handshake line accepted.
HANDSHAKE_MAX = 4096
# How long a fresh endpoint waits for its first connection before giving up.
FIRST_CONNECTION_S = 10.0
# How long a connection has to prove itself.
HANDSHAKE_S = 10.0
# How often the accept thread looks at its stop flag.
_ACCEPT_POLL_S = 0.2

type ServerFactory = Callable[
    ["JsonRpcTransport", "ChannelOpen | None"], Awaitable["ChannelServer"]
]


class EndpointRecord(ProtocolModel):
    """What a client needs to reach one shared endpoint."""

    process_id: StrictInt
    port: StrictInt = Field(ge=1, le=65535)
    token: StrictStr = Field(min_length=1)
    workspace: StrictStr = Field(min_length=1)
    version: StrictStr = Field(min_length=1)


class Handshake(ProtocolModel):
    """A connection's first line: the token from the endpoint's record."""

    token: StrictStr = Field(min_length=1)


def endpoints_directory() -> Path:
    return VIBE_HOME.path / SHARED_ENDPOINTS


def record_path(key: str) -> Path:
    return endpoints_directory() / f"{key}.json"


def lock_path(key: str) -> Path:
    return endpoints_directory() / f"{key}.lock"


def read_record(key: str) -> EndpointRecord | None:
    """The stored record at ``key``, or None when there is none to read."""
    try:
        return EndpointRecord.model_validate_json(record_path(key).read_bytes())
    except (OSError, ValueError):
        return None


def configured_seconds(name: str, default_ms: float) -> float:
    """``name`` as milliseconds from the environment, ``default_ms`` when unset."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default_ms / 1000.0
    try:
        return max(0.0, float(raw) / 1000.0)
    except ValueError:
        return default_ms / 1000.0


class _LineReader:
    """A blocking byte reader, as ``StdioJsonRpcTransport`` expects."""

    def __init__(self, file: IO[bytes]) -> None:
        self._file = file

    def readline(self) -> bytes:
        return self._file.readline()


class _SocketWriter:
    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock

    def write(self, data: bytes) -> int:
        self._sock.sendall(data)
        return len(data)

    def flush(self) -> None:
        pass


class SharedEndpoint:
    """One workspace's endpoint: its listener, its record, its own exit."""

    def __init__(self, key: str, *, workspace: Path, version: str) -> None:
        self._key = key
        self._workspace = workspace
        self._version = version
        self._token = secrets.token_hex(32)
        self._listener: socket.socket | None = None
        self._lock: IO[bytes] | None = None
        self._factory: ServerFactory | None = None
        self._live = 0
        self._stopping = False
        self._ended = asyncio.Event()
        self._idle: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._port = 0

    @property
    def port(self) -> int:
        return self._port

    @property
    def key(self) -> str:
        return self._key

    def _listen(self) -> socket.socket:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(64)
        return listener

    def _register(self) -> None:
        directory = endpoints_directory()
        directory.mkdir(mode=PRIVATE_DIRECTORY_MODE, parents=True, exist_ok=True)
        lock = lock_path(self._key).open("a+b")
        try:
            acquire_file_lock(lock)
        except BaseException:
            lock.close()
            raise
        self._lock = lock
        record = EndpointRecord(
            process_id=os.getpid(),
            port=self._port,
            token=self._token,
            workspace=str(self._workspace),
            version=self._version,
        )
        atomic_write_bytes(record_path(self._key), record.model_dump_json().encode())

    def _unregister(self) -> None:
        with contextlib.suppress(OSError):
            record_path(self._key).unlink()
        if self._lock is not None:
            with contextlib.suppress(OSError):
                release_file_lock(self._lock)
            with contextlib.suppress(OSError):
                self._lock.close()
            self._lock = None
        with contextlib.suppress(OSError):
            lock_path(self._key).unlink()

    async def serve(self, create_channel: ServerFactory) -> None:
        """Serve sessions until the last connection closes, then unregister."""
        self._loop = asyncio.get_running_loop()
        self._factory = create_channel
        self._listener = self._listen()
        self._port = self._listener.getsockname()[1]
        try:
            self._register()
        except BlockingIOError:
            # Another process took this workspace: its record is the live one.
            logger.warning("Another app-server already serves %s", self._key)
            self._listener.close()
            return
        logger.info(
            "Shared app-server endpoint %s serving on port %d", self._key, self._port
        )
        self._spawn(self._accept_loop())
        self._arm_after(FIRST_CONNECTION_S)
        try:
            await self._ended.wait()
        finally:
            self._stopping = True
            self._unregister()
            self._listener.close()
            for task in tuple(self._tasks):
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
        logger.info("Shared app-server endpoint %s stopped", self._key)

    def _spawn(self, coroutine: Awaitable[None]) -> None:
        task: asyncio.Task[None] = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _accept_loop(self) -> None:
        # Accepted on a thread: a pending accept must not hold the exit open,
        # and the listener is polled so it notices `_stopping`.
        await asyncio.to_thread(self._accept_in_thread)

    def _accept_in_thread(self) -> None:
        listener = self._listener
        assert listener is not None
        while not self._stopping:
            try:
                ready, _, _ = select.select([listener], [], [], _ACCEPT_POLL_S)
            except (OSError, ValueError):
                return
            if not ready:
                continue
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            loop = self._loop
            if loop is None or self._stopping:
                connection.close()
                return
            loop.call_soon_threadsafe(self._start, connection)

    def _start(self, connection: socket.socket) -> None:
        if self._stopping:
            connection.close()
            return
        self._spawn(self._serve(connection))

    async def _serve(self, connection: socket.socket) -> None:
        from vibe.app_server.transport import StdioJsonRpcTransport

        file = connection.makefile("rb")
        try:
            if not await self._handshake(connection, file):
                return
            self._live += 1
            self._cancel_idle()
            transport = StdioJsonRpcTransport(
                _LineReader(file), _SocketWriter(connection)
            )
            try:
                assert self._factory is not None
                server = await self._factory(transport, None)
                await server.serve()
            except Exception:
                # One session's failure ends its own connection, never a peer's.
                logger.exception("A shared app-server connection failed")
            finally:
                await transport.close()
        finally:
            with contextlib.suppress(OSError):
                file.close()
            with contextlib.suppress(OSError):
                connection.close()
            if self._live > 0:
                self._live -= 1
            if self._live == 0:
                # No session is left: nothing outlives the last one.
                self._arm_after(configured_seconds("VIBE_MUX_IDLE_MS", 0.0))

    async def _handshake(self, connection: socket.socket, file: IO[bytes]) -> bool:
        try:
            line = await asyncio.wait_for(
                asyncio.to_thread(file.readline),
                configured_seconds("VIBE_MUX_HANDSHAKE_MS", HANDSHAKE_S * 1000.0),
            )
        except TimeoutError:
            return False
        if not line or len(line) > HANDSHAKE_MAX:
            return False
        try:
            if Handshake.model_validate_json(line).token != self._token:
                return False
        except ValueError:
            return False
        connection.sendall(
            json.dumps({
                "ok": True,
                "processId": os.getpid(),
                "version": self._version,
            }).encode()
            + b"\n"
        )
        return True

    def _arm_after(self, delay: float) -> None:
        """Exit once ``delay`` passes with no connection live."""
        self._cancel_idle()
        self._idle = asyncio.ensure_future(self._exit_if_still_idle(delay))

    def _cancel_idle(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None

    async def _exit_if_still_idle(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        if self._live == 0:
            self._ended.set()


async def serve_shared_endpoint(
    key: str, *, version: str, additional_builtin_plugin_roots: tuple[Path, ...]
) -> None:
    """Serve this process as the shared endpoint of one workspace."""
    from vibe._experimental_harness import require_experimental_harness
    from vibe.app_server._process_services import ProcessServices
    from vibe.app_server._serving import serve_with
    from vibe.utils.api_keys import process_keyring_reads

    require_experimental_harness()
    services = ProcessServices.create()
    endpoint = SharedEndpoint(key, workspace=Path.cwd(), version=version)
    try:
        services.worktrees.schedule_startup_sweep()
        with process_keyring_reads().off_loop(on_read=services.config_changes.publish):
            await serve_with(
                None,
                services,
                multiplex=False,
                shared_endpoint=endpoint,
                additional_builtin_plugin_roots=additional_builtin_plugin_roots,
                agent_socket=None,
            )
    finally:
        await services.close()


__all__ = [
    "SHARED_ENDPOINTS",
    "EndpointRecord",
    "Handshake",
    "SharedEndpoint",
    "SharedEndpointMount",
    "configured_seconds",
    "endpoints_directory",
    "lock_path",
    "read_record",
    "record_path",
    "serve_shared_endpoint",
]

# The name ``serve_with`` takes (ADR 0023).
SharedEndpointMount = SharedEndpoint
