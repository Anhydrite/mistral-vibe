#!/usr/bin/env python3
"""Fast, reproducible FrontierHarness Eval benchmark loop for Vibe vs maki.

The harness drives Harbor over the pinned ``frontier-harness-eval@v1.1.0``
dataset.  Every agent runs on ``opencode-go/deepseek-v4.1-flash`` with
a matching thinking setting (``low`` by default) so the only variable is the
harness itself.

Subcommands: ``build``, ``run``, ``report`` and ``smoke``.  Standard library
only; see ``perf/README.md`` for usage and the comparison metric.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time
import tomllib

PERF_DIR = Path(__file__).resolve().parent
REPO_ROOT = PERF_DIR.parent
DIST_DIR = REPO_ROOT / "dist"
WHEEL_GLOB = "mistral_vibe-*.whl"

DEFAULT_JOBS_DIR = "/tmp/harbor-jobs"
DATASET_NAME = "frontier-harness-eval/frontier-harness-eval"
DATASET_VERSION = "v1.1.0"

#: Model name Harbor records for both agents (provider-prefixed).
HARBOR_MODEL = "openai/deepseek-v4.1-flash"
#: Model alias the CLIs are launched with.
CLI_MODEL = "deepseek-v4.1-flash"
#: The 12-task subset benchmarked by this harness.
DEFAULT_TASKS = [
    "terminal-bench/cancel-async-tasks",
    "terminal-bench/chess-best-move",
    "terminal-bench/code-from-image",
    "terminal-bench/filter-js-from-html",
    "terminal-bench/fix-git",
    "terminal-bench/gcode-to-text",
    "terminal-bench/large-scale-text-editing",
    "terminal-bench/log-summary-date-ranges",
    "terminal-bench/openssl-selfsigned-cert",
    "terminal-bench/regex-log",
    "terminal-bench/sqlite-db-truncate",
    "terminal-bench/vulnerable-secret",
]
SMOKE_TASKS = ["terminal-bench/fix-git"]

MAKI_VERSION = "0.7.2"


def maki_install(version: str = MAKI_VERSION) -> list[str]:
    """The install script for one maki release. Built per call, not once at
    import, so a run can pin a release other than ``MAKI_VERSION``.
    """
    return [
        "command -v curl >/dev/null || { apt-get update && apt-get install -y curl ca-certificates; }",
        "curl --retry 5 -fsSL -o /tmp/maki.tgz "
        "https://github.com/tontinton/maki/releases/download/"
        f"v{version}/maki-v{version}-x86_64-unknown-linux-musl.tar.gz",
        "tar -xzf /tmp/maki.tgz -C /tmp",
        "install -m 755 /tmp/maki /usr/local/bin/maki",
        "rm -f /tmp/maki.tgz",
        "maki --version",
    ]


MAKI_RUN = [
    "maki -p --model opencode-go/deepseek-v4.1-flash --yolo --trust "
    '--output-format json "$(cat "$INSTRUCTION_FILE")"'
]
MAKI_FILES = {
    "$HOME/.config/maki/init.lua": ['maki.setup({ always_thinking = "{thinking}" })']
}

VIBE_INSTALL = [
    "command -v curl >/dev/null || { apt-get update && apt-get install -y curl ca-certificates; }",
    "curl -LsSf https://astral.sh/uv/install.sh | sh",
    'export PATH="$HOME/.local/bin:$PATH"',
    "uv venv --python 3.12 /opt/vibe",
    "uv pip install --python /opt/vibe/bin/python /tmp/{wheel}",
    "/opt/vibe/bin/python -c 'import vibe; print(vibe.__version__)'",
]
# VIBE_HOME lives under the trial's $LOGS directory so its config and state
# travel with the job artifacts.
VIBE_RUN = [
    # Harbor collects $LOGS/artifacts, and only that subdirectory, so VIBE_HOME
    # goes inside it: a trial killed at the agent timeout then still leaves its
    # session transcript and config behind. Outside it, a timeout is an empty
    # stdout.log and nothing else to diagnose. Set before the CLI starts.
    "export VIBE_HOME=$LOGS/artifacts/vibe-home",
    'mkdir -p "$VIBE_HOME"',
    # supports_images must be set here: a [[models]] entry replaces the built-in
    # one, and without it the session compiles Text-only input modalities. Core
    # then swaps every image for a text placeholder, so read_file on a PNG hands
    # the model "Image file (...)" instead of the picture -- which is exactly the
    # work gcode-to-text and chess-best-move need.
    'printf \'active_model = "deepseek-v4.1-flash"\\n'
    '[[models]]\\nname = "deepseek-v4.1-flash"\\n'
    'provider = "opencode-go"\\nalias = "deepseek-v4.1-flash"\\n'
    'supports_images = true\\n'
    'thinking = "{thinking}"\\n\' > "$VIBE_HOME/config.toml"',
    "/opt/vibe/bin/vibe-headless --model deepseek-v4.1-flash --trust "
    '--output json --max-turns 200 < "$INSTRUCTION_FILE"',
]


# ---------------------------------------------------------------------------
# Errors and small helpers
# ---------------------------------------------------------------------------


class BenchError(Exception):
    """A user-actionable benchmark failure."""


def resolve_wheel(explicit: str | None) -> Path:
    """Return the wheel to upload, preferring an explicit path."""
    if explicit:
        wheel = Path(explicit).expanduser().resolve()
        if not wheel.is_file():
            raise BenchError(f"wheel not found: {wheel}")
        return wheel
    candidates = sorted(DIST_DIR.glob(WHEEL_GLOB), key=lambda p: p.stat().st_mtime)
    if not candidates:
        raise BenchError(
            f"no wheel matching {WHEEL_GLOB} in {DIST_DIR}; "
            "run `python3 perf/fhe_bench.py build` first"
        )
    return candidates[-1]


def repo_version() -> str:
    """Read the project version from pyproject.toml."""
    try:
        data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
        return str(data["project"]["version"])
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return "0.0.0"


def harbor_binary() -> str:
    """Locate the harbor executable."""
    found = shutil.which("harbor")
    if found:
        return found
    fallback = Path("~/.local/bin/harbor").expanduser()
    if fallback.is_file():
        return str(fallback)
    raise BenchError(
        "harbor not found on PATH or at ~/.local/bin/harbor; "
        'install it with: uv tool install "harbor[runta]"'
    )


def auth_json_key() -> str | None:
    """Return the opencode-go key from opencode's auth store, if present."""
    path = Path("~/.local/share/opencode/auth.json").expanduser()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    entry = data.get("opencode-go")
    if isinstance(entry, dict):
        key = entry.get("key")
        return key if isinstance(key, str) and key else None
    return entry if isinstance(entry, str) and entry else None


def resolve_api_key() -> tuple[str, str]:
    """Return ``(key, source)`` for OPENCODE_API_KEY without leaking it."""
    env_key = os.environ.get("OPENCODE_API_KEY", "").strip()
    if env_key:
        return env_key, "environment"
    stored = auth_json_key()
    if stored:
        return stored, "~/.local/share/opencode/auth.json"
    raise BenchError(
        "OPENCODE_API_KEY is not set and no opencode-go key was found in "
        "~/.local/share/opencode/auth.json; export OPENCODE_API_KEY=<key>"
    )


def split_tasks(values: list[str] | None) -> list[str]:
    """Flatten repeated ``--tasks`` flags and comma-separated values."""
    if not values:
        return list(DEFAULT_TASKS)
    tasks: list[str] = []
    for value in values:
        tasks.extend(part.strip() for part in value.split(",") if part.strip())
    unknown = [task for task in tasks if "/" not in task]
    if unknown:
        raise BenchError(
            "task names must look like 'terminal-bench/fix-git'; got: "
            + ", ".join(unknown)
        )
    return tasks


# ---------------------------------------------------------------------------
# Harbor job config
# ---------------------------------------------------------------------------


def _agent_config(
    harness: str,
    wheel: Path,
    *,
    thinking: str,
    ablate: str = "",
    maki_version: str | None = None,
) -> dict[str, object]:
    """Build one Harbor agent entry with the pinned install/run recipes.

    ``maki_version`` pins maki to a release other than ``MAKI_VERSION``, so a
    paired run can measure against the opponent a target names.
    """
    version = (maki_version or MAKI_VERSION) if harness == "maki" else repo_version()
    if harness == "vibe":
        install = [line.replace("{wheel}", wheel.name) for line in VIBE_INSTALL]
        kwargs: dict[str, object] = {
            "harness": "vibe",
            "version": version,
            "install": install,
            "run": [
                *([f'export VIBE_ABLATE="{ablate}"'] if ablate else []),
                *(line.replace("{thinking}", thinking) for line in VIBE_RUN),
            ],
            "uploads": {str(wheel): f"/tmp/{wheel.name}"},
        }
    elif harness == "maki":
        kwargs = {
            "harness": "maki",
            "version": version,
            "install": maki_install(version),
            "run": MAKI_RUN,
            "files": {
                path: [line.replace("{thinking}", thinking) for line in lines]
                for path, lines in MAKI_FILES.items()
            },
        }
    else:  # pragma: no cover - guarded by argparse choices
        raise BenchError(f"unknown agent: {harness}")
    return {
        "import_path": "adapters.command_agent:CommandAgent",
        "model_name": HARBOR_MODEL,
        "env": {"OPENCODE_API_KEY": "${OPENCODE_API_KEY}"},
        "kwargs": kwargs,
    }


def job_config(
    tasks: list[str],
    agents: list[str],
    wheel: Path,
    attempts: int,
    concurrent: int,
    job_name: str,
    vibe_thinking: str = "low",
    maki_thinking: str = "low",
    vibe_ablate: str = "",
    maki_version: str | None = None,
) -> dict[str, object]:
    """Assemble a Harbor JobConfig dict."""
    return {
        "job_name": job_name,
        "n_attempts": attempts,
        "n_concurrent_trials": concurrent,
        "environment": {"override_storage_mb": 32768},
        "datasets": [
            {"name": DATASET_NAME, "version": DATASET_VERSION, "task_names": tasks}
        ],
        "agents": [
            _agent_config(
                agent,
                wheel,
                thinking=vibe_thinking if agent == "vibe" else maki_thinking,
                ablate=vibe_ablate if agent == "vibe" else "",
                maki_version=maki_version,
            )
            for agent in agents
        ],
    }


def _run_harbor(
    config_path: Path, jobs_dir: Path, api_key: str, *, dry_run: bool
) -> int:
    """Invoke Harbor with the vendored adapter on ``sys.path``."""
    command = [
        harbor_binary(),
        "run",
        "-c",
        str(config_path),
        "--jobs-dir",
        str(jobs_dir),
        "--yes",
    ]
    if dry_run:
        command.append("--dry-run")
    env = dict(os.environ)
    env["OPENCODE_API_KEY"] = api_key
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(PERF_DIR), env.get("PYTHONPATH", "")) if part
    )
    print(f"$ {' '.join(command)}", flush=True)
    return subprocess.call(command, cwd=PERF_DIR, env=env)


def execute_job(args: argparse.Namespace, tasks: list[str], job_name: str) -> Path:
    """Write the config, run Harbor and return the job output directory."""
    wheel = resolve_wheel(args.wheel)
    agents = ["vibe", "maki"] if args.agent == "both" else [args.agent]
    jobs_dir = Path(args.jobs_dir).expanduser().resolve()
    jobs_dir.mkdir(parents=True, exist_ok=True)
    config_path = jobs_dir / f"config-{job_name}.json"
    config = job_config(
        tasks,
        agents,
        wheel,
        attempts=args.attempts,
        concurrent=args.concurrent,
        job_name=job_name,
        vibe_thinking=args.vibe_thinking,
        maki_thinking=args.maki_thinking,
        vibe_ablate=args.vibe_ablate,
        maki_version=getattr(args, "maki_version", None),
    )
    config_path.write_text(json.dumps(config, indent=2) + "\n")
    print(f"wrote config: {config_path}")
    print(f"wheel: {wheel.name} ({wheel.stat().st_size / 1e6:.1f} MB)")
    print(f"tasks: {len(tasks)}  agents: {', '.join(agents)}")

    if args.dry_run:
        print("dry run: not starting harbor")
        return jobs_dir / job_name

    api_key, source = resolve_api_key()
    print(f"OPENCODE_API_KEY loaded from {source}")
    started = time.monotonic()
    code = _run_harbor(config_path, jobs_dir, api_key, dry_run=False)
    elapsed = time.monotonic() - started
    job_path = jobs_dir / job_name
    if code != 0:
        raise BenchError(
            f"harbor exited with status {code} after {elapsed:.0f}s; inspect {job_path}"
        )
    print(f"harbor finished in {elapsed:.0f}s: {job_path}")
    return job_path


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


@dataclass
class Trial:
    """One Harbor trial reduced to the metrics this harness compares."""

    agent: str
    task: str
    passed: bool
    execution_seconds: float | None
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    turns: int | None
    model_calls: int | None = None
    version: str | None = None
    exception: str | None = None
    path: Path | None = None


@dataclass
class TaskStats:
    """Aggregated trials for one agent on one task."""

    trials: list[Trial] = field(default_factory=list)

    @property
    def pass_rate(self) -> float:
        """Fraction of attempts that passed the verifier."""
        return sum(t.passed for t in self.trials) / len(self.trials)

    @property
    def median_seconds(self) -> float | None:
        """Median agent execution time, in seconds."""
        return _median(t.execution_seconds for t in self.trials)

    @property
    def medians(self) -> dict[str, float | None]:
        """Median token and turn counts."""
        return {
            "input_tokens": _median(t.input_tokens for t in self.trials),
            "output_tokens": _median(t.output_tokens for t in self.trials),
            "cached_tokens": _median(t.cached_tokens for t in self.trials),
            "turns": _median(t.turns for t in self.trials),
            "model_calls": _median(t.model_calls for t in self.trials),
        }


def _median(values: Iterable[float | int | None]) -> float | None:
    numbers = [float(v) for v in values if isinstance(v, (int, float))]
    return statistics.median(numbers) if numbers else None


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _execution_seconds(result: dict) -> float | None:
    window = result.get("agent_execution") or {}
    started = _parse_ts(window.get("started_at"))
    finished = _parse_ts(window.get("finished_at"))
    if started and finished:
        return (finished - started).total_seconds()
    return None


def _read_agent_json(stdout_path: Path) -> dict:
    """Return the agent's final JSON result from stdout.log, if any."""
    if not stdout_path.is_file():
        return {}
    try:
        lines = stdout_path.read_text(errors="replace").splitlines()
    except OSError:
        return {}
    for line in reversed(lines):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return {}


def _int_or_none(value: object) -> int | None:
    return int(value) if isinstance(value, (int, float)) else None


def _metrics_from_agent(payload: dict) -> dict[str, int | None]:
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    # `steps` is an approximation; `model_calls` is the real number of
    # sequential model round-trips when the agent exports it.
    model_calls = _int_or_none(payload.get("model_calls"))
    turns = payload.get("num_turns")
    if turns is None:
        turns = payload.get("steps")
    cached = usage.get("cached_input_tokens")
    if cached is None:
        cached = usage.get("cache_read_input_tokens")
    return {
        "input_tokens": _int_or_none(usage.get("input_tokens")),
        "output_tokens": _int_or_none(usage.get("output_tokens")),
        "cached_tokens": _int_or_none(cached),
        "turns": _int_or_none(turns),
        "model_calls": model_calls,
    }


def _agent_version(config: dict) -> str | None:
    """The pinned version the trial ran: the Vibe wheel or ``MAKI_VERSION``."""
    version = (config.get("agent") or {}).get("kwargs", {}).get("version")
    return version if isinstance(version, str) and version else None


def _agent_name(result: dict, config: dict) -> str:
    kwargs = (config.get("agent") or {}).get("kwargs") or {}
    harness = kwargs.get("harness")
    if isinstance(harness, str) and harness:
        return harness
    return str((result.get("agent_info") or {}).get("name") or "unknown")


def _passed(result: dict) -> bool:
    rewards = (result.get("verifier_result") or {}).get("rewards") or {}
    reward = rewards.get("reward")
    return isinstance(reward, (int, float)) and float(reward) >= 1.0


def _load_trial(trial_dir: Path) -> Trial | None:
    result_path = trial_dir / "result.json"
    if not result_path.is_file() or not (trial_dir / "agent").exists():
        return None
    try:
        result = json.loads(result_path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    config: dict = {}
    config_path = trial_dir / "config.json"
    if config_path.is_file():
        try:
            config = json.loads(config_path.read_text())
        except (OSError, json.JSONDecodeError):
            config = {}
    task = str(result.get("task_name") or trial_dir.name)
    agent = _agent_name(result, config)
    metrics = _metrics_from_agent(_read_agent_json(trial_dir / "agent" / "stdout.log"))
    exception = (result.get("exception_info") or {}).get("exception_type")
    return Trial(
        agent=agent,
        version=_agent_version(config),
        task=task.split("/", 1)[-1],
        passed=_passed(result),
        execution_seconds=_execution_seconds(result),
        exception=exception,
        path=trial_dir,
        **metrics,
    )


def discover_trials(root: Path) -> list[Trial]:
    """Recursively find trial directories below ``root``."""
    if not root.is_dir():
        raise BenchError(f"jobs directory does not exist: {root}")
    trials: list[Trial] = []
    for result_path in sorted(root.rglob("result.json")):
        trial = _load_trial(result_path.parent)
        if trial is not None:
            trials.append(trial)
    if not trials:
        raise BenchError(
            f"no finished trials found under {root}; "
            "pass a harbor job directory that contains result.json files"
        )
    return trials


def _group(trials: list[Trial]) -> dict[str, dict[str, TaskStats]]:
    grouped: dict[str, dict[str, TaskStats]] = {}
    for trial in trials:
        grouped.setdefault(trial.agent, {}).setdefault(trial.task, TaskStats())
        grouped[trial.agent][trial.task].trials.append(trial)
    return grouped


def _agent_summary(tasks: dict[str, TaskStats]) -> dict[str, object]:
    all_trials = [t for stats in tasks.values() for t in stats.trials]
    task_medians = [
        s.median_seconds for s in tasks.values() if s.median_seconds is not None
    ]
    versions = [t.version for t in all_trials if t.version]
    return {
        "n_trials": len(all_trials),
        "n_tasks": len(tasks),
        "version": statistics.mode(versions) if versions else None,
        "pass_rate": sum(t.passed for t in all_trials) / len(all_trials),
        "median_agent_execution_sec": (
            statistics.median(task_medians) if task_medians else None
        ),
        "mean_agent_execution_sec": (
            sum(task_medians) / len(task_medians) if task_medians else None
        ),
        "median_tokens": {
            "input_tokens": _median(t.input_tokens for t in all_trials),
            "output_tokens": _median(t.output_tokens for t in all_trials),
            "cached_tokens": _median(t.cached_tokens for t in all_trials),
            "turns": _median(t.turns for t in all_trials),
            "model_calls": _median(t.model_calls for t in all_trials),
        },
        "tasks": {name: _task_summary(stats) for name, stats in sorted(tasks.items())},
    }


def _task_summary(stats: TaskStats) -> dict[str, object]:
    return {
        "n_trials": len(stats.trials),
        "pass_rate": stats.pass_rate,
        "median_agent_execution_sec": stats.median_seconds,
        **stats.medians,
        "failures": [
            {"exception": t.exception, "path": str(t.path)}
            for t in stats.trials
            if not t.passed
        ],
    }


def _fmt(value: object, digits: int = 0, suffix: str = "") -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.{digits}f}{suffix}"
    return f"{value}{suffix}"


def _render_leaderboard(
    grouped: dict[str, dict[str, TaskStats]],
    agents: list[str],
    versions: dict[str, str] | None = None,
) -> str:
    """Render a stable per-task matrix regardless of agent ordering."""
    tasks = sorted({task for agent in grouped.values() for task in agent})
    labels = {
        a: f"{a} {versions[a]}" if versions and a in versions else a for a in agents
    }
    rows = [
        "| task | "
        + " | ".join(f"{labels[a]} med s | {labels[a]} pass" for a in agents)
        + " |",
        "|---|" + "---|" * (len(agents) * 2),
    ]
    for task in tasks:
        cells = [f"| {task} "]
        for agent in agents:
            stats = grouped.get(agent, {}).get(task)
            if stats is None:
                cells.append("| — | — ")
                continue
            cells.append(
                f"| {_fmt(stats.median_seconds)} | {stats.pass_rate * 100:.0f}% "
            )
        rows.append("".join(cells) + "|")
    aggregate = ["| **median / pass rate** "]
    for agent in agents:
        summary = _agent_summary(grouped.get(agent, {}))
        aggregate.append(
            f"| {_fmt(summary['median_agent_execution_sec'])} "
            f"| {_fmt(summary['pass_rate'] * 100, 1)} "
        )
    rows.append("".join(aggregate) + "|")
    return "\n".join(rows)


def _compare(
    summary: dict[str, object], baseline: dict[str, object], baseline_path: Path
) -> dict[str, object]:
    """Compute the timing gate against a saved baseline's maki median."""
    baseline_agents = baseline.get("agents")
    if not isinstance(baseline_agents, dict) or "maki" not in baseline_agents:
        raise BenchError(
            f"baseline {baseline_path} has no 'agents.maki' entry; "
            "pass a report JSON produced by `report`"
        )
    maki = baseline_agents["maki"]
    base_median = (
        maki.get("median_agent_execution_sec") if isinstance(maki, dict) else None
    )
    base_pass = maki.get("pass_rate") if isinstance(maki, dict) else None
    if not isinstance(base_median, (int, float)) or base_median <= 0:
        raise BenchError(
            f"baseline {baseline_path} has no usable maki median execution time"
        )
    if "vibe" not in summary:
        raise BenchError("cannot gate: this job has no vibe trials")
    vibe = summary["vibe"]
    assert isinstance(vibe, dict)
    vibe_median = vibe.get("median_agent_execution_sec")
    vibe_pass = vibe.get("pass_rate")
    if not isinstance(vibe_median, (int, float)):
        raise BenchError("cannot gate: vibe trials have no agent_execution timing")
    improvement = (1.0 - vibe_median / float(base_median)) * 100.0
    time_ok = vibe_median <= float(base_median) * 0.75
    pass_ok = (
        isinstance(vibe_pass, (int, float))
        and isinstance(base_pass, (int, float))
        and float(vibe_pass) >= float(base_pass)
    )
    return {
        "baseline_file": str(baseline_path),
        "baseline_maki_median_sec": float(base_median),
        "baseline_maki_pass_rate": base_pass,
        "vibe_median_sec": float(vibe_median),
        "vibe_pass_rate": vibe_pass,
        "improvement_pct": improvement,
        "required_improvement_pct": 25.0,
        "time_gate_passed": time_ok,
        "pass_rate_gate_passed": pass_ok,
        "passed": time_ok and pass_ok,
    }


def produce_report(
    jobs_dir: Path, *, baseline_path: Path | None = None, output_dir: Path | None = None
) -> int:
    """Aggregate trials, write JSON + markdown, and gate on the baseline."""
    trials = discover_trials(jobs_dir)
    grouped = _group(trials)
    ordered_agents = [a for a in ("vibe", "maki") if a in grouped]
    ordered_agents += sorted(set(grouped) - set(ordered_agents))
    summary = {agent: _agent_summary(grouped[agent]) for agent in ordered_agents}
    versions = {
        agent: version
        for agent, data in summary.items()
        if isinstance((version := data.get("version")), str)
    }

    comparison = None
    baseline = None
    if baseline_path is not None:
        baseline = json.loads(baseline_path.read_text())
        comparison = _compare(summary, baseline, baseline_path)

    payload = {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "jobs_dir": str(jobs_dir),
        "n_trials": len(trials),
        "agents": summary,
        "baseline": baseline,
        "comparison": comparison,
        "metric": {
            "time": "median over tasks of each task's median agent_execution_sec",
            "gate": "vibe median <= 0.75 * baseline maki median",
            "pass_rate": "passed trials / scored trials; must not regress",
        },
        "trials": [
            {
                "agent": t.agent,
                "task": t.task,
                "passed": t.passed,
                "agent_execution_sec": t.execution_seconds,
                "input_tokens": t.input_tokens,
                "output_tokens": t.output_tokens,
                "cached_tokens": t.cached_tokens,
                "turns": t.turns,
                "model_calls": t.model_calls,
                "version": t.version,
                "exception": t.exception,
                "path": str(t.path),
            }
            for t in trials
        ],
    }
    out_dir = (output_dir or jobs_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "fhe-report.json"
    md_path = out_dir / "fhe-report.md"
    json_path.write_text(json.dumps(payload, indent=2) + "\n")

    table = _render_leaderboard(grouped, ordered_agents, versions)
    md = [f"# FHE benchmark report — {jobs_dir}", "", table, ""]
    if comparison:
        md.extend([
            "## Gate vs baseline",
            "",
            f"- baseline maki median: {comparison['baseline_maki_median_sec']:.0f}s",
            f"- vibe median: {comparison['vibe_median_sec']:.0f}s",
            f"- improvement: {comparison['improvement_pct']:.1f}% (required ≥ 25%)",
            f"- timing gate: {'PASS' if comparison['time_gate_passed'] else 'FAIL'}",
            f"- pass-rate gate: "
            f"{'PASS' if comparison['pass_rate_gate_passed'] else 'FAIL'}",
            "",
        ])
    md_path.write_text("\n".join(md))
    print(table)
    print()
    for agent in ordered_agents:
        s = summary[agent]
        print(
            f"{agent}: median {_fmt(s['median_agent_execution_sec'])}s across "
            f"{s['n_tasks']} tasks, pass rate {_fmt(s['pass_rate'] * 100, 1)}%, "
            f"{s['n_trials']} trials"
        )
    if comparison:
        print(
            f"\nvibe is {comparison['improvement_pct']:.1f}% faster than the "
            f"baseline maki median ({comparison['improvement_pct']:.1f}% vs 25% "
            "required)"
        )
        verdict = "PASS" if comparison["passed"] else "FAIL"
        print(
            f"gate: {verdict} (timing="
            f"{comparison['time_gate_passed']}, pass-rate="
            f"{comparison['pass_rate_gate_passed']})"
        )
    else:
        print("\nno --baseline given: comparison gate skipped")
    print(f"\nwrote {json_path}\nwrote {md_path}")
    if comparison and not comparison["passed"]:
        return 1
    return 0


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------


def cmd_build(_args: argparse.Namespace) -> int:
    """Build a wheel from the current tree with uv."""
    if shutil.which("uv") is None:
        raise BenchError("uv not found on PATH; install it from https://astral.sh/uv")
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    command = ["uv", "build", "--wheel", "--out-dir", str(DIST_DIR)]
    print(f"$ {' '.join(command)}", flush=True)
    code = subprocess.call(command, cwd=REPO_ROOT)
    if code != 0:
        raise BenchError(f"wheel build failed with status {code}")
    wheel = resolve_wheel(None)
    print(f"wheel: {wheel}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """Write a Harbor job config and run both agents."""
    tasks = split_tasks(args.tasks)
    job_name = args.job_name or f"fhe-{args.agent}-{args.vibe_thinking}"
    job_path = execute_job(args, tasks, job_name)
    if not args.dry_run:
        print(f"\nnext: python3 perf/fhe_bench.py report --jobs-dir {job_path}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    """Aggregate a completed job directory and gate against a baseline."""
    baseline = Path(args.baseline).expanduser().resolve() if args.baseline else None
    if baseline is not None and not baseline.is_file():
        raise BenchError(f"baseline file not found: {baseline}")
    return produce_report(
        Path(args.jobs_dir).expanduser().resolve(),
        baseline_path=baseline,
        output_dir=Path(args.output_dir).expanduser().resolve()
        if args.output_dir
        else None,
    )


def cmd_smoke(args: argparse.Namespace) -> int:
    """Run the fix-git task with both agents to validate the setup."""
    jobs_dir = Path(args.jobs_dir).expanduser().resolve()
    job_name = f"fhe-smoke-{datetime.now(UTC):%Y%m%d-%H%M%S}"
    run_args = argparse.Namespace(
        agent="both",
        tasks=list(SMOKE_TASKS),
        attempts=1,
        concurrent=args.concurrent,
        jobs_dir=str(jobs_dir),
        job_name=job_name,
        wheel=args.wheel,
        dry_run=False,
        vibe_thinking=args.vibe_thinking,
        maki_thinking=args.maki_thinking,
        vibe_ablate=args.vibe_ablate,
        maki_version=args.maki_version,
    )
    job_path = execute_job(run_args, SMOKE_TASKS, job_name)
    print("\nsmoke job finished; parsing results")
    return produce_report(job_path, baseline_path=None)


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI parser."""
    parser = argparse.ArgumentParser(
        prog="fhe_bench.py",
        description=(
            "Benchmark Vibe against maki on FrontierHarness Eval v1.1 "
            "with Harbor + Docker."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="build a wheel from the current tree")
    build.set_defaults(func=cmd_build)

    run = sub.add_parser("run", help="run a Harbor job")
    run.add_argument(
        "--agent",
        choices=("vibe", "maki", "both"),
        default="both",
        help="agent(s) to run (default: both)",
    )
    run.add_argument(
        "--tasks",
        nargs="+",
        default=None,
        help=f"task names (default: the 12-task subset); {DEFAULT_TASKS[0]} ...",
    )
    run.add_argument("--attempts", type=int, default=1, help="attempts per task")
    run.add_argument("--concurrent", type=int, default=4, help="concurrent trials")
    run.add_argument(
        "--jobs-dir",
        default=DEFAULT_JOBS_DIR,
        help=f"output root for Harbor jobs (default: {DEFAULT_JOBS_DIR})",
    )
    run.add_argument("--job-name", default=None, help="Harbor job name")
    run.add_argument("--wheel", default=None, help="wheel to upload")
    run.add_argument(
        "--vibe-thinking",
        default="low",
        choices=("off", "low", "medium", "high"),
        help="Vibe's reasoning setting (default: low)",
    )
    run.add_argument(
        "--vibe-ablate",
        default="",
        help='comma-separated VIBE_ABLATE names for the Vibe run (e.g. "no-short-reasoning")',
    )
    run.add_argument(
        "--maki-thinking",
        default="low",
        choices=("off", "low", "medium", "high"),
        help="maki's always_thinking setting (default: low)",
    )
    run.add_argument(
        "--maki-version",
        default=None,
        help=f"maki release to pin (default: {MAKI_VERSION})",
    )
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="write the config and validate it without starting trials",
    )
    run.set_defaults(func=cmd_run)

    report = sub.add_parser("report", help="aggregate results and gate")
    report.add_argument("--jobs-dir", required=True, help="completed job directory")
    report.add_argument(
        "--baseline",
        default=None,
        help="baseline fhe-report.json to compare vibe's median against",
    )
    report.add_argument(
        "--output-dir",
        default=None,
        help="where to write fhe-report.{json,md} (default: jobs dir)",
    )
    report.set_defaults(func=cmd_report)

    smoke = sub.add_parser("smoke", help="run fix-git with both agents")
    smoke.add_argument("--jobs-dir", default=DEFAULT_JOBS_DIR)
    smoke.add_argument("--wheel", default=None)
    smoke.add_argument("--vibe-thinking", default="low")
    smoke.add_argument("--maki-thinking", default="low")
    smoke.add_argument("--maki-version", default=None)
    smoke.add_argument("--vibe-ablate", default="")
    smoke.add_argument("--concurrent", type=int, default=2)
    smoke.set_defaults(func=cmd_smoke)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except BenchError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
