"""Measure how one session's memory grows with the conversation it holds.

`measure_session_memory.py` reads the memory of whole sessions; this tool grows
one session's conversation in a controlled way and reports the curve. It builds
the same per-session structures a live app server keeps for a Session — the
history projection that holds every API entry and the effect it projects, and
the rewind snapshot log — and feeds them what a long conversation produces:
turns whose tool output is large, and a file the agent keeps editing.

Run from `vibe/`:

    uv run python scripts/measure_session_growth.py
    uv run python scripts/measure_session_growth.py --turns 1200 --json

The figures are resident memory of this process (RSS from `/proc/self/status`)
minus its RSS before the first turn, so they are the growth the conversation
causes, not the interpreter's base. Compare two trees by running the tool in
each (`--checkout`), as `measure_session_memory.py` does for whole sessions.
"""

from __future__ import annotations

import argparse
import gc
import json
from pathlib import Path
import sys
import tempfile
import time

from mistralai_vibe_local_harness.session_api.app_server.session.models import (
    HistoryEntryAddedEvent,
    MessageHistoryEntry,
    TextContentBlock,
    ToolCallHistoryEntry,
    ToolResultHistoryEntry,
)
from vibe.app_server._session_api_projection import ApiHistoryProjection
from vibe.core.checkpoints.checkpointer import Checkpointer
from vibe.core.checkpoints.models import FileState

DEFAULT_TURNS = 400
DEFAULT_OUTPUT_CHARS = 40_000
DEFAULT_FILE_CHARS = 20_000


def _status_kib(name: str) -> float:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(name):
            return int(line.split()[1]) / 1024
    return float("nan")


def rss_mb() -> float:
    return _status_kib("VmRSS:")


def peak_rss_mb() -> float:
    return _status_kib("VmHWM:")


def retained_chars(projection: ApiHistoryProjection) -> int:
    """The characters of tool output the projection still holds."""
    total = 0
    for entry in projection._entries.values():
        for block in getattr(entry, "content", None) or ():
            text = getattr(block, "text", None)
            if isinstance(text, str):
                total += len(text)
        result = getattr(entry, "result", None)
        if result is not None:
            total += len(json.dumps(result, default=str))
    for public in projection._history:
        state = getattr(public, "state", None)
        text = getattr(state, "output_text", None)
        if isinstance(text, str):
            total += len(text)
        output = getattr(state, "output", None)
        if output is not None:
            total += len(json.dumps(output, default=str))
    return total


def _turn(projection: ApiHistoryProjection, turn: int, output_chars: int) -> int:
    """Apply one Turn's events; return the characters of output it added."""
    now = int(time.time() * 1000)
    text = f"turn {turn}: output of a large tool result\n"
    text = (text + "x" * output_chars)[:output_chars]
    # A live result carries the output more than once: the content the model
    # read, the runtime's structured result, and the effect annotation it sent.
    result_text = text.encode().decode()
    annotation_text = f"{text} ".rstrip()
    projection.apply(
        HistoryEntryAddedEvent(
            type="history_entry_added",
            entry=MessageHistoryEntry(
                id=f"user-{turn}",
                index=3 * turn,
                turn_id=f"turn-{turn}",
                generation_status="completed",
                created_at=now,
                updated_at=now,
                role="user",
                content=[TextContentBlock(text=f"turn {turn}: run it")],
            ),
        )
    )
    projection.apply(
        HistoryEntryAddedEvent(
            type="history_entry_added",
            entry=ToolCallHistoryEntry(
                id=f"effect-{turn}:call",
                index=3 * turn + 1,
                turn_id=f"turn-{turn}",
                generation_status="completed",
                created_at=now,
                updated_at=now,
                tool_call_id=f"call-{turn}",
                tool_kind="local",
                name="bash",
                arguments={"command": "cat big.log"},
            ),
        )
    )
    projection.apply(
        HistoryEntryAddedEvent(
            type="history_entry_added",
            entry=ToolResultHistoryEntry(
                id=f"effect-{turn}:result",
                index=3 * turn + 2,
                turn_id=f"turn-{turn}",
                generation_status="completed",
                created_at=now,
                updated_at=now,
                tool_call_id=f"call-{turn}",
                name="bash",
                content=[TextContentBlock(text=text)],
                result={"stdout": result_text, "exit_code": 0},
                annotations={
                    "vibe.effect": {
                        "detail": {"kind": "tool", "toolName": "bash"},
                        "state": {
                            "status": "completed",
                            "outputText": annotation_text,
                            "display": {"success": True, "message": "bash"},
                        },
                        "title": "bash",
                    }
                },
            ),
        )
    )
    projection.take_history()
    return len(text)


def _snapshot(
    checkpointer: Checkpointer, path: Path, turn: int, file_chars: int
) -> None:
    """Record one Turn's rewind snapshot of a file the agent keeps editing."""
    checkpointer.begin_turn(turn)
    checkpointer.record_pre_edit(path, FileState.from_text("y" * file_chars))
    checkpointer.record_post_edit(
        path, FileState.from_text(f"{'y' * file_chars}\n# turn {turn}\n")
    )
    checkpointer.seal_turn()


def measure(
    turns: int,
    output_chars: int,
    file_chars: int,
    sample_every: int,
    *,
    rewind: bool = True,
) -> dict[str, object]:
    workdir = Path(tempfile.mkdtemp(prefix="vibe-session-growth-"))
    tracked = workdir / "tracked.py"
    tracked.write_text("y" * file_chars)
    projection = ApiHistoryProjection("growth-measure", [workdir])
    checkpointer = Checkpointer()

    baseline = rss_mb()
    samples: list[dict[str, float]] = []
    written = 0
    for turn in range(1, turns + 1):
        written += _turn(projection, turn, output_chars)
        if rewind:
            _snapshot(checkpointer, tracked, turn, file_chars)
        if turn % sample_every == 0 or turn == 1:
            gc.collect()
            samples.append({
                "turn": turn,
                "rss_mb": round(rss_mb() - baseline, 1),
                "written_mb": round(written / 1e6, 2),
                "retained_mb": round(retained_chars(projection) / 1e6, 2),
            })
    gc.collect()
    return {
        "turns": turns,
        "tool_output_chars": output_chars,
        "file_chars": file_chars,
        "baseline_rss_mb": round(baseline, 1),
        "final_rss_mb": round(rss_mb(), 1),
        "growth_mb": round(rss_mb() - baseline, 1),
        "peak_rss_mb": round(peak_rss_mb(), 1),
        "written_mb": round(written / 1e6, 2),
        "retained_mb": round(retained_chars(projection) / 1e6, 2),
        "checkpoint_events": len(checkpointer._events),
        "samples": samples,
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--turns", type=int, default=DEFAULT_TURNS)
    parser.add_argument("--output-chars", type=int, default=DEFAULT_OUTPUT_CHARS)
    parser.add_argument("--file-chars", type=int, default=DEFAULT_FILE_CHARS)
    parser.add_argument("--sample-every", type=int, default=100)
    parser.add_argument(
        "--no-rewind",
        action="store_true",
        help="leave out the rewind snapshot log, to measure the transcript alone",
    )
    parser.add_argument("--json", action="store_true", help="print the run as JSON")
    args = parser.parse_args(argv)

    result = measure(
        args.turns,
        args.output_chars,
        args.file_chars,
        args.sample_every,
        rewind=not args.no_rewind,
    )
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    print(
        f"{result['turns']} turns, {args.output_chars} characters of tool output "
        f"each, a {args.file_chars}-character file edited every turn"
    )
    print(f"{'turns':>6} {'written MB':>11} {'retained MB':>12} {'RSS growth MB':>14}")
    for sample in result["samples"]:  # type: ignore[union-attr]
        print(
            f"{sample['turn']:>6} {sample['written_mb']:>11.2f} "
            f"{sample['retained_mb']:>12.2f} {sample['rss_mb']:>14.2f}"
        )
    print(f"{'peak':>6} {'':>11} {'':>12} {result['peak_rss_mb']:>14.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
