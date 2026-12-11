"""Bounding the tool output one Session's history keeps in memory."""

from __future__ import annotations

import re

from pydantic import JsonValue

from mistralai_vibe_local_harness.session_api.app_server.session.models import (
    TextContentBlock,
    ToolResultHistoryEntry,
)
from vibe.app_server._history_retention import (
    RELEASED_PREVIEW_CHARS,
    released_result,
    retained_chars,
)


def _result(text: str, *, result: JsonValue | None = None) -> ToolResultHistoryEntry:
    return ToolResultHistoryEntry(
        id="result-1",
        index=2,
        turn_id="turn-1",
        generation_status="complete",
        created_at=11,
        updated_at=12,
        tool_call_id="call-1",
        name="bash",
        content=[TextContentBlock(text=text)],
        result=result if result is not None else {"stdout": text, "exit_code": 0},
        annotations={},
    )


def test_a_released_output_keeps_a_preview_and_says_how_to_see_it_again() -> None:
    """*Prepare*: A tool result carrying 10 000 characters of output.
    *Do*: Release it.
    *Assert*: The entry keeps its identity and name, its text starts with the
        output's head and ends with a marker naming what was released and how
        to see it again.
    """
    # Prepare
    text = "first line of the log\n" + "x" * 9_981

    # Do
    released = released_result(_result(text))

    # Assert
    assert released is not None
    assert (released.id, released.tool_call_id, released.name) == (
        "result-1",
        "call-1",
        "bash",
    )
    shown = released.content[0] if released.content else None
    assert isinstance(shown, TextContentBlock)
    assert text.startswith(shown.text[:RELEASED_PREVIEW_CHARS])
    assert re.search(
        r"\n\.\.\. \[released from memory: \d+ characters of this tool output "
        r"were released to keep this session bounded; run the tool again to "
        r"see them\]$",
        shown.text,
    )
    assert retained_chars(released) < retained_chars(_result(text)) / 10


def test_a_released_output_keeps_the_shape_of_a_structured_result() -> None:
    """*Prepare*: A result whose structured output carries a long file body.
    *Do*: Release it.
    *Assert*: The structure survives — a client still reads the keys it
        renders — while the long strings and long lists are cut.
    """
    # Prepare
    entry = _result(
        "ok",
        result={
            "stdout": "y" * 5_000,
            "exit_code": 0,
            "files": [f"path-{index}" for index in range(100)],
        },
    )

    # Do
    released = released_result(entry)

    # Assert
    assert released is not None
    output = released.result
    assert isinstance(output, dict)
    assert output["exit_code"] == 0
    assert isinstance(output["stdout"], str)
    assert len(output["stdout"]) < 1_000
    files = output["files"]
    assert isinstance(files, list)
    assert len(files) < 100
    assert "released from memory" in str(files[-1])


def test_releasing_the_same_output_twice_changes_nothing_more() -> None:
    """*Prepare*: A released result.
    *Do*: Release it again.
    *Assert*: Nothing is left to release: the preview is not cut again and no
        marker is stacked on the marker.
    """
    # Prepare
    released = released_result(_result("z" * 10_000))
    assert released is not None

    # Do
    again = released_result(released)

    # Assert
    assert again is None


def test_a_short_output_is_not_released() -> None:
    """*Prepare*: A result of a few characters and one with no content at all.
    *Do*: Release each.
    *Assert*: Neither changes: releasing is for what holds memory.
    """
    # Prepare
    short = _result("ok", result={"exit_code": 0})
    empty = _result("", result={})

    # Do
    released = (released_result(short), released_result(empty))

    # Assert
    assert released == (None, None)


def test_a_released_output_of_one_text_result_stays_readable() -> None:
    """*Prepare*: A result whose output is one long text block.
    *Do*: Release it.
    *Assert*: The preview a reader sees is the beginning of the real output,
        long enough to tell which tool produced what.
    """
    # Prepare
    text = "".join(f"line {index}\n" for index in range(4_000))

    # Do
    released = released_result(_result(text))

    # Assert
    assert released is not None
    shown = released.content[0] if released.content else None
    assert isinstance(shown, TextContentBlock)
    assert text.startswith(shown.text[:RELEASED_PREVIEW_CHARS])
