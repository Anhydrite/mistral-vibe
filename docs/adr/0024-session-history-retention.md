# 0024 A Session's transcript keeps a bounded amount of tool output in memory

## Decision

A Session's history projection keeps its newest tool output up to a per-Session
budget (`TOOL_OUTPUT_RETENTION_CHARS`, `vibe/app_server/_history_retention.py`)
and *releases* the older results beyond it.

- A released result keeps its entry, its id, its Turn, its index and its tool
  name, so the transcript, the rewind anchors and the client's entry identity
  are unchanged.
- Its payload becomes a head preview of the output followed by a marker naming
  how many characters were released and how to see them again.
- The newest result is never released, whatever its size: the per-entry output
  cap already bounds one output, and releasing it would hide what the user just
  asked for.
- Release is a normal history change, returned to the caller like any other, so
  a connected client replaces the entry rather than keeping a stale copy.
- Nothing backed by disk is dropped: the transcript on disk, resume, and a
  re-run of the tool still give the output whole.

## Rationale

History is the part of a Session's memory that followed the length of its
conversation: measured with `scripts/measure_session_growth.py`, a session of
1 200 Turns with 40 kB of tool output each held 155.8 MiB, growing linearly and
without end; with the budget it holds 24.1 MiB, and the output part stops
growing with Turn count. Each result was held several times over — content,
structured result, effect annotation, projected effect — and none of it was
bounded.

The tradeoff is that reading far back in a long transcript shows released
outputs as a preview plus a marker instead of the whole text. That is the
visible price of the bound, and it is recoverable: the output is still on disk
and a re-run gives it again. Rejected alternatives: bounding only the client
projection (half the copies), and paging whole old entries out of the
projection (a much larger change to reads, rewind anchors and windows).

## Agent Guidance

- Bound what a Session *keeps*; never drop what a Session can *re-read*. A new
  per-session cache of tool payloads needs a budget and a visible marker too.
- Releasing must stay idempotent and must not reorder, renumber or drop entries:
  rewind anchors and client entry identity depend on them.
- When a holder of conversation data grows with Turn count, measure it with
  `scripts/measure_session_growth.py` before and after, and record the curve in
  `docs/session-memory.md`.

## Flag To User When

- A change would make a released output unrecoverable, or would hide the marker
  from the reader.
- Bounding a structure would make a rewind, a resume, or a transcript read lose
  content rather than show less of it.
