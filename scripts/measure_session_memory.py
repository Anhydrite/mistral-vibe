#!/usr/bin/env python3
"""Measure the resident memory of a Vibe session: its launcher and its app server.

A Vibe session is two processes: the Rust launcher (``vibe-rs``) and the Python
app server (``vibe-app-server``) it starts. This prints one row per session with
each process's resident set size (RSS), as ``ps`` reports it, and the row's sum:
the number a user feels.

Two ways to measure, so that a before/after comparison runs on the same base:

- **live** (default): find the sessions running on this machine from ``/proc``.
  Reads them where they are, without touching them.
- **spawn** (``--spawn N``): start ``N`` fresh app servers on the code you point
  it at, initialize one connection on each the way a client does, wait
  ``--settle`` seconds, then measure. Every process it starts is terminated
  when the run ends (SIGTERM, then SIGKILL after a grace period), so it never
  touches another session.

``--detail`` adds each process's anonymous and file-backed resident bytes
(``RssAnon``/``RssFile``), which separates the heap from the mapped shared
objects. ``--json`` prints the rows as JSON instead of a table.

Examples::

    # The sessions running right now
    uv run python scripts/measure_session_memory.py

    # Three fresh sessions from this checkout, measured after 20 s
    uv run python scripts/measure_session_memory.py --spawn 3 --settle 20 \
        --python .venv/bin/python --checkout .

    # The same shape on an installed build
    uv run python scripts/measure_session_memory.py --spawn 3 --settle 20

Method notes, so two runs compare:

- RSS is read from ``/proc/<pid>/status`` in kibibytes and reported in MiB.
  Shared file mappings are counted in every process that maps them, so the sum
  of a row is slightly larger than the machine's true cost (``--detail``'s
  ``file`` column is that part).
- Child processes of the app server (a tool's subprocess, an MCP server child)
  are not part of the row: they appear and disappear with the work, and this
  measures what a session holds.
- Spawn measurements must use the same interpreter, the same VIBE_HOME content
  and the same ``--settle`` on both sides. ``--home`` defaults to a fresh
  scratch home, which is what keeps them comparable.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import select
import shlex
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any

SHARED_START_TIMEOUT_S = 60.0
SERVER_COMMAND = "vibe-app-server"
# The Rust TUI sets its own process title; a launcher that kept its argv[0].
LAUNCHER_COMMANDS = frozenset({"vibe-rs", "vibe"})
LAUNCHER_EXES = frozenset({"vibe-rs", "vibe"})
STATUS_KEYS = {"VmRSS": "rss_kb", "RssAnon": "anon_kb", "RssFile": "file_kb"}
CLIENT_INFO = {
    "name": "vibe_memory_probe",
    "title": "Vibe memory probe",
    "version": "1",
}
INITIALIZE_TIMEOUT_S = 120.0
VALUE_WIDTH = 12


@dataclass(frozen=True)
class Process:
    """One process as ``/proc`` describes it."""

    pid: int
    ppid: int
    command: str
    exe: str
    rss_kb: int
    anon_kb: int = 0
    file_kb: int = 0


@dataclass(frozen=True)
class Session:
    """One launcher and the app server it runs."""

    label: str
    launcher: Process | None
    server: Process

    def total_kb(self) -> int:
        return self.server.rss_kb + (self.launcher.rss_kb if self.launcher else 0)


def parse_status(text: str) -> tuple[int, int, int]:
    """The ``(rss, anon, file)`` kibibytes of a ``/proc/<pid>/status`` body."""
    found = dict.fromkeys(STATUS_KEYS.values(), 0)
    for line in text.splitlines():
        name, _, raw = line.partition(":")
        key = STATUS_KEYS.get(name.strip())
        if key is None:
            continue
        found[key] = int(raw.split()[0])
    return found["rss_kb"], found["anon_kb"], found["file_kb"]


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _basename(path: str) -> str:
    return os.path.basename(path.rstrip("/"))


def _process_at(pid_dir: Path) -> Process | None:
    pid = int(pid_dir.name)
    status = _read_text(pid_dir / "status")
    if not status:
        return None
    rss_kb, anon_kb, file_kb = parse_status(status)
    ppid = 0
    for line in status.splitlines():
        if line.startswith("PPid:"):
            ppid = int(line.split()[1])
            break
    argv = _read_text(pid_dir / "cmdline").split("\0")
    command = _basename(argv[0]) if argv and argv[0] else ""
    try:
        exe = _basename(os.readlink(pid_dir / "exe"))
    except OSError:
        exe = ""
    return Process(pid, ppid, command, exe, rss_kb, anon_kb, file_kb)


def read_processes(proc: Path = Path("/proc")) -> list[Process]:
    """Every process this user can read under ``proc``."""
    out: list[Process] = []
    try:
        entries = list(proc.iterdir())
    except OSError:
        return out
    for entry in entries:
        if not entry.name.isdigit():
            continue
        process = _process_at(entry)
        if process is not None:
            out.append(process)
    return out


def is_server(process: Process) -> bool:
    return process.command == SERVER_COMMAND


def is_launcher(process: Process) -> bool:
    return process.command in LAUNCHER_COMMANDS or process.exe in LAUNCHER_EXES


def pair_sessions(processes: list[Process]) -> list[Session]:
    """Pair every app server with the nearest launcher ancestor it runs under."""
    by_pid = {process.pid: process for process in processes}
    sessions: list[Session] = []
    for server in sorted(
        (process for process in processes if is_server(process)),
        key=lambda process: process.rss_kb,
        reverse=True,
    ):
        launcher: Process | None = None
        seen: set[int] = set()
        ancestor = by_pid.get(server.ppid)
        while ancestor is not None and ancestor.pid not in seen:
            if is_launcher(ancestor):
                launcher = ancestor
                break
            seen.add(ancestor.pid)
            ancestor = by_pid.get(ancestor.ppid)
        sessions.append(Session(f"pid {server.pid}", launcher, server))
    return sessions


def summarize(sessions: list[Session]) -> dict[str, float | int]:
    """Totals of one measurement: per-session medians, extremes and the sum."""
    totals = [session.total_kb() / 1024 for session in sessions]
    servers = [session.server.rss_kb / 1024 for session in sessions]
    launchers = [
        session.launcher.rss_kb / 1024 for session in sessions if session.launcher
    ]
    if not totals:
        return {"sessions": 0}
    return {
        "sessions": len(totals),
        "launcher_median_mib": round(statistics.median(launchers), 1)
        if launchers
        else 0.0,
        "server_median_mib": round(statistics.median(servers), 1),
        "server_min_mib": round(min(servers), 1),
        "server_max_mib": round(max(servers), 1),
        "total_median_mib": round(statistics.median(totals), 1),
        "total_sum_mib": round(sum(totals), 1),
    }


def _mib(kib: int) -> str:
    return f"{kib / 1024:{VALUE_WIDTH}.1f}"


def render_table(sessions: list[Session], *, detail: bool) -> str:
    """The rows and their summary, in MiB."""
    header = (
        f"{'session':<14}{'launcher':>{VALUE_WIDTH}}{'app server':>{VALUE_WIDTH}}"
        f"{'total':>{VALUE_WIDTH}}"
    )
    if detail:
        header += f"{'anon':>{VALUE_WIDTH}}{'file':>{VALUE_WIDTH}}"
    lines = [header]
    for session in sessions:
        launcher = (
            _mib(session.launcher.rss_kb)
            if session.launcher
            else f"{'-':>{VALUE_WIDTH}}"
        )
        row = (
            f"{session.label:<14}{launcher}{_mib(session.server.rss_kb)}"
            f"{_mib(session.total_kb())}"
        )
        if detail:
            row += f"{_mib(session.server.anon_kb)}{_mib(session.server.file_kb)}"
        lines.append(row)
    summary = summarize(sessions)
    if summary["sessions"]:
        lines.append("")
        lines.append(
            "app server MiB: "
            f"median {summary['server_median_mib']}, "
            f"min {summary['server_min_mib']}, "
            f"max {summary['server_max_mib']}; "
            f"per-session total median {summary['total_median_mib']} MiB, "
            f"sum {summary['total_sum_mib']} MiB over {summary['sessions']} sessions"
        )
    return "\n".join(lines)


def _checkout_interpreter(args: argparse.Namespace) -> str:
    return args.python or str(Path(args.checkout) / ".venv" / "bin" / "python")


def _spawn_command(args: argparse.Namespace) -> list[str]:
    if args.checkout is not None:
        return [
            _checkout_interpreter(args),
            "-c",
            "from vibe.app_server.stdio import main; main()",
        ]
    return shlex.split(args.app_server_cmd or SERVER_COMMAND)


def _spawn_env(args: argparse.Namespace, home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["VIBE_HOME"] = str(home)
    env.pop("VIBE_PERF_PROBE_DIR", None)
    if args.checkout is not None:
        root = str(Path(args.checkout).resolve())
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = root if not existing else os.pathsep.join([root, existing])
    return env


def _read_line(fd: int, pending: bytearray, deadline: float) -> bytes | None:
    """One line from ``fd``, or ``None`` at end of file or past ``deadline``."""
    while True:
        end = pending.find(b"\n")
        if end >= 0:
            line = bytes(pending[:end])
            del pending[: end + 1]
            return line
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            return None
        chunk = os.read(fd, 65536)
        if not chunk:
            return None
        pending += chunk


def _initialize(process: subprocess.Popen[bytes]) -> int | None:
    """Send ``initialize`` on the server's channel; return its pid once answered."""
    assert process.stdin is not None and process.stdout is not None
    request = {
        "jsonrpc": "2.0",
        "id": "memory-probe",
        "method": "initialize",
        "params": {"clientInfo": CLIENT_INFO, "capabilities": {}},
    }
    process.stdin.write(json.dumps(request).encode() + b"\n")
    process.stdin.flush()
    fd = process.stdout.fileno()
    pending = bytearray()
    deadline = time.monotonic() + INITIALIZE_TIMEOUT_S
    while True:
        line = _read_line(fd, pending, deadline)
        if line is None:
            return None
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if message.get("id") != "memory-probe":
            continue
        if "error" in message:
            raise SystemExit(f"initialize failed: {message['error']}")
        process.stdin.write(b'{"jsonrpc":"2.0","method":"initialized","params":{}}\n')
        process.stdin.flush()
        result = message.get("result", {})
        return int(result.get("processId") or result.get("process_id") or process.pid)


def spawn_sessions(args: argparse.Namespace, home: Path) -> list[Session]:
    """Start ``args.spawn`` app servers, initialize them, and measure them."""
    command = _spawn_command(args)
    env = _spawn_env(args, home)
    stderr_path = home / "spawn-stderr.log"
    started: list[subprocess.Popen[bytes]] = []
    pids: list[int] = []
    try:
        with stderr_path.open("wb") as stderr:
            for _ in range(args.spawn):
                process = subprocess.Popen(
                    command,
                    cwd=str(args.cwd or os.getcwd()),
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=stderr,
                    start_new_session=True,
                )
                started.append(process)
                pid = _initialize(process)
                if pid is None:
                    raise SystemExit(
                        f"an app server did not answer initialize; see {stderr_path}"
                    )
                pids.append(pid)
        time.sleep(args.settle)
        # No launcher: these servers run under this script, not under one.
        by_pid = {process.pid: process for process in read_processes()}
        sessions: list[Session] = []
        for pid in pids:
            server = by_pid.get(pid)
            if server is None:
                print(
                    f"warning: app server {pid} stopped before it was measured",
                    file=sys.stderr,
                )
                continue
            sessions.append(Session(f"pid {pid}", None, server))
        return sessions
    finally:
        for process in started:
            _stop(process)


SHARED_KEY = "memory-probe"


def _shared_record(home: Path) -> Path:
    return home / "active" / "mux" / f"{SHARED_KEY}.json"


def shared_sessions(args: argparse.Namespace, home: Path) -> list[Session]:
    """Start one shared app server, open ``args.shared`` sessions on it, and
    measure that one process: what every session of a workspace then costs.
    """
    command = [*_spawn_command(args), "--shared-endpoint", SHARED_KEY]
    env = _spawn_env(args, home)
    stderr_path = home / "shared-stderr.log"
    record_path = _shared_record(home)
    opened: list[tuple[socket.socket, Any]] = []
    with stderr_path.open("wb") as stderr:
        process = subprocess.Popen(
            command,
            cwd=str(args.cwd or os.getcwd()),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + SHARED_START_TIMEOUT_S
            while not record_path.exists():
                if process.poll() is not None or time.monotonic() > deadline:
                    raise SystemExit(
                        f"the shared app server did not register; see {stderr_path}"
                    )
                time.sleep(0.05)
            record = json.loads(record_path.read_text())
            for _ in range(args.shared):
                sock = socket.create_connection(
                    ("127.0.0.1", record["port"]), timeout=INITIALIZE_TIMEOUT_S
                )
                file = sock.makefile("rwb")
                file.write(json.dumps({"token": record["token"]}).encode() + b"\n")
                file.flush()
                if not json.loads(file.readline()).get("ok"):
                    raise SystemExit("the shared app server refused this session")
                request = {
                    "jsonrpc": "2.0",
                    "id": "memory-probe",
                    "method": "initialize",
                    "params": {"clientInfo": CLIENT_INFO, "capabilities": {}},
                }
                file.write(json.dumps(request).encode() + b"\n")
                file.flush()
                file.write(b'{"jsonrpc":"2.0","method":"initialized","params":{}}\n')
                file.flush()
                opened.append((sock, file))
            time.sleep(args.settle)
            by_pid = {entry.pid: entry for entry in read_processes()}
            server = by_pid.get(int(record["processId"]))
            if server is None:
                print(
                    "warning: the shared app server stopped before it was measured",
                    file=sys.stderr,
                )
                return []
            return [Session(f"one process, {args.shared} session(s)", None, server)]
        finally:
            for sock, file in opened:
                file.close()
                sock.close()
            _stop(process)


def _stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=15)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Measure the resident memory of a Vibe session (launcher + app server)."
    )
    parser.add_argument(
        "--spawn",
        type=int,
        metavar="N",
        help="start N fresh app servers on the given code instead of reading live sessions",
    )
    parser.add_argument(
        "--shared",
        type=int,
        metavar="N",
        help=(
            "start one shared app-server (--shared-endpoint) and open N sessions "
            "on it, instead of one process each"
        ),
    )
    parser.add_argument(
        "--settle",
        type=float,
        metavar="S",
        help="spawn mode: seconds to wait after initialize before measuring (10)",
    )
    parser.add_argument(
        "--home",
        type=Path,
        metavar="DIR",
        help="spawn mode: VIBE_HOME for the spawned servers (a fresh scratch home)",
    )
    parser.add_argument(
        "--checkout",
        type=Path,
        metavar="ROOT",
        help="spawn mode: run the app server from this checkout (PYTHONPATH=ROOT)",
    )
    parser.add_argument(
        "--python",
        metavar="PATH",
        help="spawn mode: interpreter for --checkout (ROOT/.venv/bin/python)",
    )
    parser.add_argument(
        "--app-server-cmd",
        metavar="CMD",
        help=f"spawn mode: app-server command without --checkout ({SERVER_COMMAND})",
    )
    parser.add_argument(
        "--cwd", type=Path, metavar="DIR", help="spawn mode: the servers' cwd"
    )
    parser.add_argument(
        "--detail",
        action="store_true",
        help="also report each app server's anonymous and file-backed bytes",
    )
    parser.add_argument(
        "--json", action="store_true", help="print the rows as JSON, not a table"
    )
    return parser


def _rows(sessions: list[Session]) -> list[dict[str, object]]:
    return [
        {
            "session": session.label,
            "launcher_pid": session.launcher.pid if session.launcher else None,
            "launcher_rss_mib": round(session.launcher.rss_kb / 1024, 1)
            if session.launcher
            else None,
            "server_pid": session.server.pid,
            "server_rss_mib": round(session.server.rss_kb / 1024, 1),
            "server_anon_mib": round(session.server.anon_kb / 1024, 1),
            "server_file_mib": round(session.server.file_kb / 1024, 1),
            "total_mib": round(session.total_kb() / 1024, 1),
        }
        for session in sessions
    ]


SPAWN_ONLY_OPTIONS = ("settle", "home", "checkout", "python", "cwd", "app_server_cmd")


def _reject_spawn_only_options(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> None:
    """Refuse a spawn-only option given without ``--spawn``, rather than ignore it."""
    if args.spawn is not None or args.shared is not None:
        return
    given = [name for name in SPAWN_ONLY_OPTIONS if getattr(args, name) is not None]
    if given:
        flags = ", ".join("--" + name.replace("_", "-") for name in given)
        parser.error(f"{flags} require --spawn or --shared")


def _validate_app_server_command(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> None:
    """Check an explicit ``--app-server-cmd`` before it reaches ``Popen``."""
    if args.app_server_cmd is None:
        return
    try:
        command = shlex.split(args.app_server_cmd)
    except ValueError as error:
        parser.error(f"--app-server-cmd is not a valid command: {error}")
    if not command:
        parser.error("--app-server-cmd is empty")
    if shutil.which(command[0]) is None:
        parser.error(f"app server command not found: {command[0]}")


def _validate_spawn_paths(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> None:
    """Check the paths spawn mode will use, so a typo is a usage error."""
    if args.spawn < 1:
        parser.error(f"--spawn must be at least 1, not {args.spawn}")
    if args.checkout is not None and not args.checkout.is_dir():
        parser.error(f"--checkout is not a directory: {args.checkout}")
    if args.cwd is not None and not args.cwd.is_dir():
        parser.error(f"--cwd is not a directory: {args.cwd}")
    if args.home is not None and args.home.exists() and not args.home.is_dir():
        parser.error(f"--home is not a directory: {args.home}")
    if args.checkout is not None:
        interpreter = _checkout_interpreter(args)
        if shutil.which(interpreter) is None:
            parser.error(
                f"interpreter does not exist or is not executable: {interpreter}"
            )


def _validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    _reject_spawn_only_options(parser, args)
    args.settle = 10.0 if args.settle is None else args.settle
    if not math.isfinite(args.settle) or args.settle < 0:
        parser.error(
            f"--settle must be a finite non-negative number, not {args.settle}"
        )
    if args.python is not None and args.checkout is None:
        parser.error("--python requires --checkout")
    if args.checkout is not None and args.app_server_cmd is not None:
        parser.error("--checkout and --app-server-cmd cannot be combined")
    _validate_app_server_command(parser, args)
    args.app_server_cmd = args.app_server_cmd or SERVER_COMMAND
    if args.spawn is not None and args.shared is not None:
        parser.error("--spawn and --shared cannot be combined")
    if args.spawn is not None:
        _validate_spawn_paths(parser, args)
    if args.shared is not None and args.shared < 1:
        parser.error(f"--shared must be at least 1, not {args.shared}")
    if args.shared is not None:
        _validate_spawn_paths(parser, argparse.Namespace(**{**vars(args), "spawn": 1}))


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _validate_args(parser, args)
    scratch: Path | None = None
    if args.spawn is not None or args.shared is not None:
        if args.home is not None:
            home = args.home
            try:
                home.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                parser.error(f"--home cannot be created: {error}")
        else:
            scratch = Path(tempfile.mkdtemp(prefix="vibe-memory-"))
            home = scratch
        sessions = (
            shared_sessions(args, home)
            if args.shared is not None
            else spawn_sessions(args, home)
        )
    else:
        sessions = pair_sessions(read_processes())
    if scratch is not None:
        shutil.rmtree(scratch, ignore_errors=True)
    if not sessions:
        reason = (
            "no running Vibe session found"
            if args.spawn is None and args.shared is None
            else "no spawned app server was still running to be measured"
        )
        print(reason, file=sys.stderr)
        return 1
    if args.json:
        print(
            json.dumps(
                {"sessions": _rows(sessions), "summary": summarize(sessions)}, indent=2
            )
        )
    else:
        print(render_table(sessions, detail=args.detail))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
