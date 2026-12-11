"""Bound the tool output one Session keeps in memory, oldest released first.

A Session's history projection holds, for every tool result the Session ever
produced, the Session API entry and the effect projected from it. Each holds
the output more than once: the result entry carries the text in its content
blocks, again in the runtime's structured ``result``, and once more in the
``vibe.effect`` annotation the runtime sent, and each of those projects into a
``outputText`` and an ``output`` on the public entry. Measured on one Session of
400 turns with 40 kB of tool output each, the projection alone grows by ~20 MB
and the whole app-server process by ~80 MB, linearly and without end.

Retention keeps a bounded budget of the newest tool output per Session and
*releases* the oldest beyond it: a released entry keeps its id, its place in the
transcript and its tool name, but its payload becomes a short head preview and
a marker. Nothing is lost: the transcript on disk is untouched, so reopening
the Session reads the output back from the runtime, and the tool can always be
run again. The marker says so, so a released output is visible to the reader
rather than a silently empty result.
"""

from __future__ import annotations

from typing import Final

from pydantic import JsonValue

from mistralai_vibe_local_harness.session_api.app_server.session.models import (
    TextContentBlock,
    ToolResultHistoryEntry,
)

# The characters of tool output a Session keeps verbatim: its most recent
# results. Past this, the oldest results are released. 4 MB of text is around
# a hundred results of 40 kB, or forty of the 100 kB a result may carry.
TOOL_OUTPUT_RETENTION_CHARS: Final[int] = 4_000_000
# What a released result still shows of itself: enough for the reader to
# recognise the output and see where it came from.
RELEASED_PREVIEW_CHARS: Final[int] = 400
# A list a result carries is cut to this many items when it is released, so a
# million short strings cannot hold the memory a released text gave up.
RELEASED_LIST_ITEMS: Final[int] = 32
# Longest string a released payload keeps before its preview ends.
RELEASED_STRING_CHARS: Final[int] = 400
_RELEASED_SUFFIX: Final[str] = "released to keep this session bounded"


def released_marker(omitted: int) -> str:
    """What a released tool output says in its place."""
    return (
        f"\n... [released from memory: {omitted} characters of this tool output "
        "were released to keep this session bounded; run the tool again to see "
        "them]"
    )


def retained_chars(entry: ToolResultHistoryEntry) -> int:
    """The characters of output ``entry`` keeps: its content, result and annotations."""
    return (
        _text_chars(entry.content)
        + _json_chars(entry.result)
        + _json_chars(entry.annotations)
    )


def released_result(entry: ToolResultHistoryEntry) -> ToolResultHistoryEntry | None:
    """``entry`` with its output released; None when it carries nothing to release.

    Idempotent: an entry that is already released keeps its preview and marker,
    so releasing the same entry again changes nothing.
    """
    text = _text_of(entry.content)
    if _RELEASED_SUFFIX in text:
        return None
    omitted = retained_chars(entry) - RELEASED_PREVIEW_CHARS
    if omitted <= 0:
        return None
    marker = released_marker(omitted)
    content = [TextContentBlock(text=f"{text[:RELEASED_PREVIEW_CHARS]}{marker}")]
    result = _released_json(entry.result)
    annotations = _released_json(entry.annotations)
    if result == entry.result and annotations == entry.annotations:
        return None
    return entry.model_copy(
        update={"content": content, "result": result, "annotations": annotations}
    )


def _text_of(content: object) -> str:
    """The text ``content`` holds, as the reader sees it."""
    if not isinstance(content, list):
        return ""
    return "\n".join(
        block.text for block in content if isinstance(block, TextContentBlock)
    )


def _text_chars(content: object) -> int:
    """The characters of ``content``, counted without building the joined text."""
    if not isinstance(content, list):
        return 0
    return sum(
        len(block.text) for block in content if isinstance(block, TextContentBlock)
    )


def _json_chars(value: JsonValue) -> int:
    match value:
        case str():
            return len(value)
        case list():
            return len(value) + sum(_json_chars(item) for item in value)
        case dict():
            return sum(len(key) + _json_chars(item) for key, item in value.items())
        case _:
            return 0


def _released_json(value: JsonValue) -> JsonValue:
    """``value`` with long strings and long lists released, structure kept.

    The list of an output keeps its shape, so a client still renders the effect:
    an output that became a bare marker string would lose the detail its card
    reads. Only the parts that hold memory are cut.
    """
    match value:
        case str():
            if len(value) <= RELEASED_STRING_CHARS:
                return value
            return f"{value[:RELEASED_PREVIEW_CHARS]}{released_marker(len(value))}"
        case list():
            items: list[JsonValue] = [
                _released_json(item) for item in value[:RELEASED_LIST_ITEMS]
            ]
            if len(value) > RELEASED_LIST_ITEMS:
                items.append(
                    f"... [{len(value) - RELEASED_LIST_ITEMS} more items released "
                    "from memory]"
                )
            return items
        case dict():
            return {key: _released_json(item) for key, item in value.items()}
        case _:
            return value


__all__ = [
    "RELEASED_PREVIEW_CHARS",
    "TOOL_OUTPUT_RETENTION_CHARS",
    "released_marker",
    "released_result",
    "retained_chars",
]
