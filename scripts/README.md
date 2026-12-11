# Project Management Scripts

This directory contains scripts that support import-time correctness checks and startup-cost analysis.

## Import checks

Run both before merging any `TYPE_CHECKING` / lazy-import change (see `AGENTS.md`).

### `check_import_contracts.py` — runtime cross-file gate

```bash
uv run python scripts/check_import_contracts.py
```

Imports every `from <mod> import <name>` across `vibe/` and `tests/` to verify it resolves at runtime. Catches cross-file re-exports ruff `TC004` (per-file) misses. Also rebuilds Pydantic models to catch lazily-failing field types. Missing non-vibe deps are non-blocking warnings.

### `suggest_lazy_imports.py` — informational

```bash
uv run scripts/suggest_lazy_imports.py          # flat listing
uv run scripts/suggest_lazy_imports.py --stats  # per-rule counts
uv run scripts/suggest_lazy_imports.py --tree   # directory tree
uv run scripts/suggest_lazy_imports.py --check  # CI gate (exit 1 on findings)
```

Reports deferral candidates: `TC001`–`TC003` (annotation-only) and `[lazy]` (single-function heuristic). Not gated.

## Import Analysis

`check_startup_import_cost.py` builds the `mistral-vibe` wheel, installs it into a
fresh venv, and reports cold import cost for each target declared in
`startup_import_cost.vibe.toml`:

- wall time and total imported module count,
- the slowest modules by self time (via `python -X importtime`),
- file-operation call count under `strace` (Linux only; skipped elsewhere),
- installed wheel size.

Each command may carry an optional `budget`. Commands without a budget are
measured and reported but never fail the run, so a config can ship budget-free
and be filled in from a baseline run (observed count + ~10% headroom). Once a
`budget` is set, exceeding it exits non-zero. The shipped `startup_import_cost.vibe.toml`
already carries baselined budgets, so a regression overshoot fails the step.

The shipped budgets cover `import vibe` (68), `from vibe.acp.entrypoint import
main` (620) and `import vibe.app_server.stdio` (888); `strace_code` measures the
app-server import.

### Usage

```bash
# Run the measurement (enforces budgets when set; exits non-zero on overshoot)
uv run scripts/check_startup_import_cost.py

# Measure an existing venv interpreter instead of building and installing a
# wheel (skips the wheel-size report; the path must be a venv interpreter)
uv run scripts/check_startup_import_cost.py --python .venv/bin/python

# Override the project or config
uv run scripts/check_startup_import_cost.py --project vibe --config path/to/config.toml
```

## Session memory

`measure_session_memory.py` reports the resident memory (RSS) of a Vibe session:
the Rust launcher and the Python app server it runs, plus their sum — the number
a user feels. In its default live mode it reads `/proc` only, so it works on any
build and never touches a session it measures.

```bash
# The sessions running on this machine, largest first
uv run python scripts/measure_session_memory.py --detail

# Three fresh sessions from this checkout, measured 20 s after they initialize
uv run python scripts/measure_session_memory.py --spawn 3 --settle 20 \
    --python .venv/bin/python --checkout .

# The same shape on the installed build, with the rows as JSON
uv run python scripts/measure_session_memory.py --spawn 3 --json

# Three sessions on ONE shared app-server (`--shared-endpoint`, ADR 0023)
uv run python scripts/measure_session_memory.py --shared 3 --settle 4 \
    --python .venv/bin/python --checkout .
```

`--shared N` starts a single app server with `--shared-endpoint`, opens N
sessions on it through the registry it writes to `$VIBE_HOME/active/mux`, and
reports that one process: the row is what N sessions cost together, so compare
it with the `sum` of a `--spawn N` run to see what the shared base saves.

`--detail` adds each app server's anonymous and file-backed resident bytes
(`RssAnon`/`RssFile`), separating the heap from mapped shared objects. In
`--spawn` mode every process the tool starts is terminated when the run ends
(SIGTERM, then SIGKILL after a grace period), and `--checkout ROOT` (with `--python` naming its interpreter,
defaulting to `ROOT/.venv/bin/python`) runs the app server from another tree,
which is how a before/after comparison runs on the same measurement.

Method notes, so two runs compare: RSS comes from `/proc/<pid>/status` in
kibibytes and is reported in MiB; shared file mappings are counted in every
process that maps them (the `file` column is that part); a server's own child
processes (a tool subprocess, an MCP server) are not part of the row. Spawn
measurements need the same interpreter, the same `VIBE_HOME` content and the
same `--settle` on both sides; `--home` defaults to a fresh scratch home, which
is what keeps them comparable.

### `measure_session_growth.py` — how a session's memory grows with its turns

`scripts/measure_session_growth.py` holds a session's conversation open and
grows it: one Turn at a time, each with a large tool output, plus a file the
agent keeps editing, and reports resident growth against turns and bytes:

```bash
# 400 turns of 40 kB of tool output, sampling every 100 turns
uv run python scripts/measure_session_growth.py

# The transcript alone, without the rewind snapshot log
uv run python scripts/measure_session_growth.py --turns 1200 --no-rewind

# The same run as JSON, for a before/after comparison
uv run python scripts/measure_session_growth.py --json
```

It builds the app server's own per-session structures (`ApiHistoryProjection`,
`Checkpointer`) rather than starting a server, so it needs no model and takes
seconds per hundred turns. Figures are RSS growth over the process's baseline,
so compare runs with the same interpreter and the same arguments.

For the shape of a whole workload rather than one session, use
`scripts.perf.budget` (with turns and tool calls, ~40 s) or `scripts.perf` (a
five-minute load test across many sessions); both report per-process memory
next to the work a server did.
