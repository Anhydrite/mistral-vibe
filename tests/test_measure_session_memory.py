from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys
import time

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _load_script(module_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(module_name, SCRIPTS_DIR / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


measure = _load_script(
    "_measure_session_memory_under_test", "measure_session_memory.py"
)


# The kernel's own documentation of /proc/<pid>/status fixes these keys and
# units, so a body in that format is the independent oracle for the parser.
STATUS = """\
Name:\tvibe-app-server
Umask:\t0022
State:\tS (sleeping)
Tgid:\t4242
Pid:\t4242
PPid:\t4100
VmRSS:\t  136704 kB
RssAnon:\t  113664 kB
RssFile:\t   23040 kB
Threads:\t19
"""


def _write_process(
    proc: Path,
    pid: int,
    *,
    ppid: int,
    argv0: str,
    exe: str,
    rss_kb: int,
    anon_kb: int = 0,
    file_kb: int = 0,
) -> None:
    directory = proc / str(pid)
    directory.mkdir(parents=True)
    (directory / "status").write_text(
        f"Name:\t{Path(argv0).name}\nPPid:\t{ppid}\n"
        f"VmRSS:\t{rss_kb} kB\nRssAnon:\t{anon_kb} kB\nRssFile:\t{file_kb} kB\n"
    )
    (directory / "cmdline").write_bytes(argv0.encode() + b"\0--multiplex\0")
    target = directory / "exe-target"
    target.write_text("")
    (directory / "exe").symlink_to(target)


def test_parse_status_reads_the_kernel_fields_in_kibibytes() -> None:
    assert measure.parse_status(STATUS) == (136704, 113664, 23040)


def test_parse_status_reports_missing_fields_as_zero() -> None:
    assert measure.parse_status("Name:\tvibe\nPPid:\t1\n") == (0, 0, 0)


def test_read_processes_reads_every_numeric_pid_directory(tmp_path: Path) -> None:
    _write_process(
        tmp_path,
        4242,
        ppid=4100,
        argv0="vibe-app-server",
        exe="python3.12",
        rss_kb=1024,
        anon_kb=900,
        file_kb=124,
    )
    (tmp_path / "not-a-pid").mkdir()

    processes = measure.read_processes(tmp_path)

    assert len(processes) == 1
    process = processes[0]
    assert (process.pid, process.ppid) == (4242, 4100)
    assert process.command == "vibe-app-server"
    assert (process.rss_kb, process.anon_kb, process.file_kb) == (1024, 900, 124)


def _process(pid: int, ppid: int, command: str, rss_kb: int, *, exe: str = ""):
    return measure.Process(pid, ppid, command, exe, rss_kb)


def test_pair_sessions_finds_the_launcher_above_a_shell_between_them() -> None:
    processes = [
        _process(100, 1, "bash", 9_000),
        _process(200, 100, "vibe", 40_000, exe="vibe-rs"),
        _process(300, 200, "vibe-app-server", 136_000),
        # A tool subprocess of the server is not a session of its own.
        _process(400, 300, "bash", 3_000),
    ]

    sessions = measure.pair_sessions(processes)

    assert len(sessions) == 1
    session = sessions[0]
    assert session.server.pid == 300
    assert session.launcher is not None
    assert session.launcher.pid == 200
    assert session.total_kb() == 176_000


def test_pair_sessions_keeps_a_server_whose_launcher_is_gone() -> None:
    processes = [_process(300, 1, "vibe-app-server", 136_000)]

    sessions = measure.pair_sessions(processes)

    assert len(sessions) == 1
    assert sessions[0].launcher is None
    assert sessions[0].total_kb() == 136_000


def test_pair_sessions_orders_the_largest_server_first() -> None:
    processes = [
        _process(300, 1, "vibe-app-server", 60_000),
        _process(310, 1, "vibe-app-server", 180_000),
    ]

    sessions = measure.pair_sessions(processes)

    assert [session.server.pid for session in sessions] == [310, 300]


def test_summarize_medians_min_max_and_sum_per_session() -> None:
    sessions = [
        measure.Session(
            "a", _process(1, 0, "vibe-rs", 30 * 1024), _process(2, 1, "s", 100 * 1024)
        ),
        measure.Session(
            "b", _process(3, 0, "vibe-rs", 40 * 1024), _process(4, 3, "s", 200 * 1024)
        ),
        measure.Session(
            "c", _process(5, 0, "vibe-rs", 50 * 1024), _process(6, 5, "s", 300 * 1024)
        ),
    ]

    summary = measure.summarize(sessions)

    assert summary["sessions"] == 3
    assert summary["launcher_median_mib"] == 40.0
    assert summary["server_median_mib"] == 200.0
    assert summary["server_min_mib"] == 100.0
    assert summary["server_max_mib"] == 300.0
    assert summary["total_median_mib"] == 240.0
    assert summary["total_sum_mib"] == (130 + 240 + 350)


def test_summarize_of_no_session_reports_only_the_count() -> None:
    assert measure.summarize([]) == {"sessions": 0}


def test_render_table_prints_a_row_per_session_and_the_summary() -> None:
    sessions = [
        measure.Session(
            "pid 300",
            _process(200, 0, "vibe", 40 * 1024),
            _process(300, 200, "s", 100 * 1024),
        )
    ]

    rendered = measure.render_table(sessions, detail=False)

    assert "pid 300" in rendered
    assert "140.0" in rendered  # the row's launcher + app server sum
    assert "sum 140.0 MiB over 1 sessions" in rendered


def test_render_table_ends_every_column_where_its_header_ends() -> None:
    sessions = [
        measure.Session(
            "pid 300",
            _process(200, 0, "vibe", 40 * 1024),
            _process(300, 200, "s", 100 * 1024),
        )
    ]

    for detail in (False, True):
        header, row = measure.render_table(sessions, detail=detail).splitlines()[:2]
        assert len(header) == len(row)
        for label, value in (
            ("launcher", "40.0"),
            ("app server", "100.0"),
            ("total", "140.0"),
        ):
            end = header.index(label) + len(label)
            assert row[:end].endswith(value)


def test_initialize_reads_the_process_id_off_the_channel() -> None:
    # The stdio channel's contract: one JSON-RPC message per line, answered by
    # id, with the result serialized by alias (processId), as the app server's
    # own InitializeResponse is.
    server = (
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    message = json.loads(line)\n"
        "    if message.get('method') == 'initialize':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': message['id'],\n"
        "            'result': {'processId': 4242}}), flush=True)\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", server],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert measure._initialize(process) == 4242
    finally:
        process.kill()
        process.wait()


def test_initialize_gives_up_on_a_server_that_never_answers(monkeypatch) -> None:
    monkeypatch.setattr(measure, "INITIALIZE_TIMEOUT_S", 0.3)
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        started = time.monotonic()
        assert measure._initialize(process) is None
        assert time.monotonic() - started < 5
    finally:
        process.kill()
        process.wait()


@pytest.mark.parametrize("spawn", ["0", "-2"])
def test_spawn_below_one_is_rejected(spawn: str, capsys) -> None:
    with pytest.raises(SystemExit) as exit_info:
        measure.main(["--spawn", spawn])

    assert exit_info.value.code == 2
    assert "--spawn" in capsys.readouterr().err


def test_main_fails_when_every_spawned_server_stopped(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(measure, "spawn_sessions", lambda args, home: [])

    assert measure.main(["--spawn", "1", "--home", str(tmp_path)]) == 1


def test_negative_settle_is_rejected(capsys) -> None:
    with pytest.raises(SystemExit) as exit_info:
        measure.main(["--spawn", "1", "--settle", "-5"])

    assert exit_info.value.code == 2
    assert "--settle" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["--checkout", "."],
        ["--python", "python3"],
        ["--home", "somewhere"],
        ["--cwd", "."],
        ["--settle", "5"],
        ["--app-server-cmd", "vibe-app-server"],
    ],
)
def test_spawn_only_options_need_spawn(argv, monkeypatch, capsys) -> None:
    def fail(*_args, **_kwargs):
        raise AssertionError("a live measurement must not run")

    monkeypatch.setattr(measure, "read_processes", fail)
    with pytest.raises(SystemExit) as exit_info:
        measure.main(argv)

    assert exit_info.value.code == 2
    assert argv[0] in capsys.readouterr().err


def test_missing_checkout_is_a_usage_error(tmp_path: Path, capsys) -> None:
    with pytest.raises(SystemExit) as exit_info:
        measure.main(["--spawn", "1", "--checkout", str(tmp_path / "absent")])

    assert exit_info.value.code == 2
    assert "--checkout" in capsys.readouterr().err


def test_checkout_without_its_interpreter_is_a_usage_error(
    tmp_path: Path, capsys
) -> None:
    # A checkout with no .venv would otherwise surface as a Popen traceback.
    (tmp_path / "vibe").mkdir()

    with pytest.raises(SystemExit) as exit_info:
        measure.main(["--spawn", "1", "--checkout", str(tmp_path)])

    assert exit_info.value.code == 2
    assert "interpreter does not exist" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["--python", sys.executable], "--python requires --checkout"),
        (
            ["--checkout", ".", "--app-server-cmd", "vibe-app-server"],
            "cannot be combined",
        ),
    ],
)
def test_ignored_spawn_combinations_are_usage_errors(
    argv, expected, capsys
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        measure.main(["--spawn", "1", *argv])

    assert exit_info.value.code == 2
    assert expected in capsys.readouterr().err


def test_cwd_that_is_a_file_is_a_usage_error(tmp_path: Path, capsys) -> None:
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("x", encoding="utf-8")

    with pytest.raises(SystemExit) as exit_info:
        measure.main(["--spawn", "1", "--cwd", str(regular_file)])

    assert exit_info.value.code == 2
    assert "--cwd" in capsys.readouterr().err


@pytest.mark.parametrize("settle", ["nan", "inf", "-inf"])
def test_non_finite_settle_is_rejected(settle: str, capsys) -> None:
    # time.sleep raises ValueError/OverflowError on these instead of sleeping.
    with pytest.raises(SystemExit) as exit_info:
        measure.main(["--spawn", "1", "--settle", settle])

    assert exit_info.value.code == 2
    assert "--settle" in capsys.readouterr().err


def test_home_that_is_a_file_is_a_usage_error(tmp_path: Path, capsys) -> None:
    regular_file = tmp_path / "not-a-home"
    regular_file.write_text("x", encoding="utf-8")

    with pytest.raises(SystemExit) as exit_info:
        measure.main(["--spawn", "1", "--home", str(regular_file)])

    assert exit_info.value.code == 2
    assert "--home" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("cmd", "expected"),
    [
        ("   ", "--app-server-cmd is empty"),
        ("vibe-app-server-that-does-not-exist", "app server command not found"),
        ("vibe-app-server '", "not a valid command"),
    ],
)
def test_unusable_app_server_command_is_a_usage_error(
    cmd: str, expected: str, capsys
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        measure.main(["--spawn", "1", "--app-server-cmd", cmd])

    assert exit_info.value.code == 2
    assert expected in capsys.readouterr().err


def test_interpreter_that_is_not_executable_is_a_usage_error(
    tmp_path: Path, capsys
) -> None:
    interpreter = tmp_path / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("", encoding="utf-8")

    with pytest.raises(SystemExit) as exit_info:
        measure.main(["--spawn", "1", "--checkout", str(tmp_path)])

    assert exit_info.value.code == 2
    assert "not executable" in capsys.readouterr().err


def test_python_resolved_on_path_is_accepted(monkeypatch, tmp_path: Path) -> None:
    # Popen would run a PATH name, so the boundary must not reject it.
    name = next(
        (
            candidate
            for candidate in ("python3", Path(sys.executable).name)
            if measure.shutil.which(candidate) is not None
        ),
        None,
    )
    if name is None:
        pytest.skip("no interpreter name is on PATH")

    monkeypatch.setattr(measure, "spawn_sessions", lambda args, home: [])

    assert (
        measure.main(
            ["--spawn", "1", "--checkout", str(tmp_path), "--python", name]
        )
        == 1
    )


def test_initialize_without_a_reported_pid_uses_the_spawned_one() -> None:
    server = (
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    message = json.loads(line)\n"
        "    if message.get('method') == 'initialize':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': message['id'],\n"
        "            'result': {}}), flush=True)\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", server],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert measure._initialize(process) == process.pid
    finally:
        process.kill()
        process.wait()
