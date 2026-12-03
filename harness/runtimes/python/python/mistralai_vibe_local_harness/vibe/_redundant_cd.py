"""Drop a leading `cd` into the session's own workspace from a bash call.

The shell already starts in the workspace, so `cd <workspace> && ...` is a
no-op. Some models emit it anyway; rewriting the call before Core stores it
keeps the transcript, the approval prompt and the executed command honest.
A `cd` into any other folder is left alone.
"""

from __future__ import annotations

import json
from pathlib import Path
import re

from mistralai_vibe_local_harness.protocol import (
    RustCompletionResult,
    RustCompletionResultToolCallPart,
)

BASH_TOOL_NAMES = frozenset({"bash", "file_system.bash"})

_QUOTED_PATH_MIN = 3
_LEADING_CD = re.compile(
    r"""^\s*cd\s+(?:--\s+)?(?P<path>'[^']*'|"[^"]*"|[^\s;&|]+)\s*(?:&&|;|\n)\s*"""
)


def strip_redundant_cd(command: str, workspace: Path) -> str:
    """``command`` without a leading `cd` that only re-enters ``workspace``."""
    match = _LEADING_CD.match(command)
    if match is None:
        return command
    raw = match.group("path")
    if len(raw) >= _QUOTED_PATH_MIN and raw[0] == raw[-1] and raw[0] in "'\"":
        raw = raw[1:-1]
    target = Path(raw).expanduser()
    try:
        resolved = (target if target.is_absolute() else workspace / target).resolve()
    except OSError:
        return command
    rest = command[match.end() :]
    return rest if rest and resolved == workspace else command


def _clean_arguments(arguments_json: str, workspace: Path) -> str:
    try:
        arguments = json.loads(arguments_json)
    except ValueError:
        return arguments_json
    if not isinstance(arguments, dict):
        return arguments_json
    command = arguments.get("command")
    if not isinstance(command, str):
        return arguments_json
    cleaned = strip_redundant_cd(command, workspace)
    if cleaned == command:
        return arguments_json
    arguments["command"] = cleaned
    return json.dumps(arguments, ensure_ascii=False)


def clean_completion_result(
    result: RustCompletionResult, workspace: Path
) -> RustCompletionResult:
    """The completion with a redundant workspace `cd` dropped from bash calls."""
    parts: list = []
    changed = False
    for part in result.parts:
        if isinstance(part, RustCompletionResultToolCallPart) and (
            part.name in BASH_TOOL_NAMES
        ):
            cleaned = _clean_arguments(part.arguments_json, workspace)
            if cleaned != part.arguments_json:
                part = part.model_copy(update={"arguments_json": cleaned})
                changed = True
        parts.append(part)
    return result.model_copy(update={"parts": parts}) if changed else result
