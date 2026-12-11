# What a Vibe session costs in memory

A Vibe session is two processes: the Rust launcher (`vibe-rs`, 26–57 MiB) and the
Python app server it starts (`vibe-app-server`, 218–384 MiB). The app server is
the whole cost, and it splits into a per-process base that every session pays
again, and the conversation data the session holds.

Measured on the machine these numbers come from, with
[`scripts/measure_session_memory.py`](../scripts/README.md#session-memory):

| measurement | what the figure covers | MiB |
| --- | --- | ---: |
| one live session, seven measured | its launcher | 26.3-57.1 |
| one live session, seven measured | its app server | 218.0-384.0 |
| one live session, seven measured | the session: launcher plus app server | 244.3-441.0 |
| the seven live sessions | all seven sessions, launchers and app servers | 2261.1 |
| one fresh session, no conversation, six measured | its app server | 132.9-133.8 |
| the six fresh sessions | their six app servers only | 798.9 |
| one app server holding six idle sessions | that process | 150.7 |
| the same process after its six sessions each ran a turn | that process | 194.6 |

## Where the memory goes

**A fresh app server costs 133 MiB before it has a conversation.** Of that,
22.3 MiB is file-backed (mapped shared objects) and 110.7 MiB is anonymous heap.
It is the import graph the session path needs, not a cache: `import
vibe.app_server.stdio` alone is 26 MiB, and the server's first `initialize`
takes the process to 124 MiB. `python -X importtime`-style accounting puts 945
modules on that path, and a `tracemalloc` snapshot at that point traces 63.6 MB
of Python objects, 33.6 MB of it import machinery (module and code objects).

**Conversation data is the rest.** Loading a 14 MiB session journal into a fresh
server costs 23 MiB (`session/read` after `initialize`: 123.7 → 146.9 MiB); a
1 MiB journal costs 12 MiB. Running turns adds more: the budget workload's six
scripted sessions took a server from 128.6 MiB to 178.8 MiB, adding 8.4 MiB per
held session,
and the real sessions measured above sit 85–250 MiB over the base after hours of
tool output.
That part is the conversation the session is keeping, not a cache that can be
evicted without changing what the session knows.

**Nothing grows while a session is idle.** A server measured 25 s after its last
request was the same size, and the `empty` shared scenario of
[`scripts.perf`](../scripts/perf/README.md) keeps the same footprint after
closing every session (only GC objects drop, 157k → 65k).

## What a long conversation accumulates, and what is now bounded

The conversation part of the figure above used to grow with the length of the
conversation, in the app server's own process. `scripts/measure_session_growth.py`
grows one session's structures in a controlled way — a Turn every time, each
with 40 kB of tool output, a 20 kB file edited every Turn — and reports resident
growth (`/proc/self/status`) against the turns and the bytes accumulated.

The projection that holds a Session's history keeps each tool result more than
once: the Session API entry's content, the runtime's structured `result`, the
`vibe.effect` annotation it sent, and the public effect projected from them. All
of it is in `vibe/app_server/_session_api_projection.py`
(`ApiHistoryProjection._entries`, `._slots`, `._history`). Before this change
nothing bounded it:

| turns | tool output written | transcript growth before | transcript growth now |
| ---: | ---: | ---: | ---: |
| 400 | 16 MB | 52.6 MiB | 11.2 MiB |
| 1200 | 48 MB | 155.8 MiB | 24.1 MiB |

A session now keeps its newest 4 000 000 characters of tool output
(`TOOL_OUTPUT_RETENTION_CHARS` in `vibe/app_server/_history_retention.py`) and
*releases* the older ones: a released result keeps its entry, its id, its Turn
and its tool name, and shows a 400-character head of the output followed by
`... [released from memory: N characters of this tool output were released to
keep this session bounded; run the tool again to see them]`. The release is a
normal history change, so a connected client replaces the entry. Nothing is
lost: the transcript on disk is untouched, so reopening the Session reads the
output back from the runtime, and the tool can always be run again.

What still grows with a long session, measured on the same workload:

- **Rewind snapshots.** `vibe/core/checkpoints/checkpointer.py`
  (`Checkpointer._events`, filled by `RewindFileSnapshots` in
  `vibe/app_server/_unified_harness_snapshots.py`) keeps every edited file's
  content, before and after, for every Turn: on this workload the process grows
  ~0.16 MiB per Turn with a 20 kB file, unbounded in turns. This is the largest
  remaining term and the next thing to bound.
- **The transcript's entries themselves.** After the release, the per-Turn cost
  is the entries, not their payload: ~0.02 MiB per Turn at 40 kB of output per
  Turn, whatever the output size. Bounding it means paging old entries out of
  the projection, which is a larger change than this one.

`measure_session_growth.py --no-rewind` measures the transcript alone; without
it both structures grow.

```bash
uv run python scripts/measure_session_growth.py
uv run python scripts/measure_session_growth.py --turns 1200 --no-rewind --json
```

## What does not help, measured

The base is live memory, not fragmentation or an unused import block:

| change | result |
| --- | --- |
| `MALLOC_ARENA_MAX=2` | 127.4 MiB vs 127.8 MiB baseline: noise |
| `PYTHONMALLOC=malloc` | 132.8 MiB: worse |
| `malloc_trim(0)` after startup | no change |
| deferring the multiplex import off the single-connection stdio path | 132.9 vs 133.0 MiB: 0.1 MiB, and the multiplex module is on the session path anyway |

Every module the server imports at startup is imported on a session's own path,
so moving an import later moves the cost to the first request that needs it
instead of removing it. Shaving the base means changing what a session runs, not
when it imports it.

## The lever is one app server per home, not one per session

The launcher starts a separate app server per session, so the six measured empty
sessions paid the 133 MiB base six times: 798.9 MiB, where one app-server process
holding the same six costs 150.7 MiB. On the seven real sessions measured above,
6 × 133 MiB ≈ 798 MiB of their 2261.1 MiB total is that same base repeated, which
is why they cost 244.3–441.0 MiB each. The app server already serves
several sessions in one process (`vibe-app-server --multiplex`, one channel per
client), which is what Vibe Desktop's pool does, and what `run_server/pool.rs` in
the Rust CLI already does for headless runs: one process, one channel per run.

Measured with the same tools on those shapes, one process holds six sessions for
150.7 MiB empty (25.1 MiB per held session) and 194.6 MiB once each has run its
turns (32.4 MiB per held session), where six separate ones cost 798.9 MiB: the
turns add 43.9 MiB, 7.3 MiB per held session, on top of the shared base. The
saving is that duplicated base, and it needs no change to what a session holds:
the per-session data (85–250 MiB on those real sessions) moves with the session
either way.

**The terminal client does this, by default.** One app server serves every
session of a workspace (`vibe-app-server --shared-endpoint`, [ADR
0023](adr/0023-shared-app-server-endpoint.md)): a session connects to it over
loopback TCP instead of starting a process of its own, and the endpoint exits
when its last session does. Nothing has to be configured: an installed `vibe`
shares, and two sessions of one directory cost one 133 MiB base instead of two.

**What that shares, and the failure it shares.** One process serves one
workspace, and its crash domain is that workspace: if the shared app server dies,
every session of that directory dies with it, and no session of any other
directory is affected. A lost session is not lost work, since journals are on
disk and `vibe --continue` resumes it, but the terminal closes. Opt out with
`VIBE_SHARED_APP_SERVER=0` when a workspace cannot afford one restart; replays
and a diagnostic `VIBE_APP_SERVER_CMD` never share, so a measurement always
starts its own server. Measured with the same tool on the same day, one
process holding N empty sessions against N separate app servers:

| sessions | N separate app servers | one shared app server | saved |
| ---: | ---: | ---: | ---: |
| 1 | 132.6 MiB | 130.2 MiB | 2.4 |
| 2 | 264.3 MiB | 129.7 MiB | 134.6 |
| 3 | 396.0 MiB | 129.9 MiB | 266.1 |

The saving is the base each extra process paid: 133.0 MiB per additional
session, and it does not grow with the sessions the shared one holds. What made
it an architecture decision rather than a bounded fix is unchanged: a shared
process has one crash domain per workspace, one plugin and trust view per
connection, and the client-side state rules of ADR 0016 still apply. Measure
either shape with:

```bash
uv run python scripts/measure_session_memory.py --spawn 6 --settle 10
uv run python -m scripts.perf.budget run            # six sessions, turns, one process
uv run python -m scripts.perf shared run .@local --scenarios empty --counts 1,6
```

## What was measured here, and what was not

Every figure in the table above was read on the machine this was written on, with
the tools in this repository, in December 2026: seven live sessions read from
`/proc`, six app servers spawned from this checkout, one multiplexed app server
holding six sessions with a scripted model, and one real session journal loaded
into a fresh server. None of the table's numbers is an estimate, and the commands
below reproduce them.

Three things were not exercised while this was written, and none of them is
claimed as covered:

1. The script's argument checks against a running installation: the usage errors
   are covered by tests, not driven against the installed CLI.
2. The table's figures against values the product reports about itself: they come
   from `/proc`, the kernel's accounting for the process, not from a metric the
   app server exposes.
3. A parseable verdict field in the ACP pipeline agent's output: the live
   validation pass of this change produced no structured verdict, which is why
   the coverage below is what these commands reproduce, not a scenario matrix.

To reproduce the table:

```bash
# the seven live sessions: launcher, app server, total, and the anon/file split
uv run python scripts/measure_session_memory.py --detail

# six fresh sessions, one process each (the launcher-free rows)
uv run python scripts/measure_session_memory.py --spawn 6 --settle 10 --detail \
    --checkout . --python .venv/bin/python

# one process holding six sessions: idle, and after each has run a turn
uv run python -m scripts.perf shared run .@local --scenarios empty --counts 1,6
uv run python -m scripts.perf.budget run
```

The journal-load figures (a 14 MiB session costing 23 MiB, a 1 MiB one costing
12 MiB) came from an ad-hoc probe that opened a real session on a fresh app
server and read `/proc/<pid>/statm` after `initialize` and again after
`session/read`; that probe is not kept in the tree, so treat those two numbers as
the reading they are rather than as a reproducible run.
