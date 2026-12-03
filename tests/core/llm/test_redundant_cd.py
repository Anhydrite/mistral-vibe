from __future__ import annotations

import json
from pathlib import Path

import pytest

from mistralai_vibe_local_harness.protocol import (
    RustCompletionResult,
    RustCompletionResultToolCallPart,
    RustTokenUsage,
)
from mistralai_vibe_local_harness.vibe._redundant_cd import (
    clean_completion_result,
    strip_redundant_cd,
)

_WORKSPACE = Path("/home/test")


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("cd /home/test && nano index.html", "nano index.html"),
        ("cd /home/test/ && nano index.html", "nano index.html"),
        ("cd '/home/test' && nano index.html", "nano index.html"),
        ('cd "/home/test" && nano index.html', "nano index.html"),
        ("cd -- /home/test && nano index.html", "nano index.html"),
        ("cd /home/test; nano index.html", "nano index.html"),
        ("cd /home/test\nnano index.html", "nano index.html"),
        ("cd . && nano index.html", "nano index.html"),
        ("cd ./ && nano index.html", "nano index.html"),
        ("  cd /home/test && nano index.html", "nano index.html"),
    ],
)
def test_a_cd_into_the_workspace_is_a_no_op(command: str, expected: str) -> None:
    assert strip_redundant_cd(command, _WORKSPACE) == expected


@pytest.mark.parametrize(
    "command",
    [
        "cd /home/test/src && nano index.html",
        "cd /elsewhere && nano index.html",
        "cd .. && nano index.html",
        "cd - && nano index.html",
        "cd /home/test",
        "cd /home/test &&",
        "nano index.html && cd /home/test",
        "cd /home/test 2>/dev/null && nano index.html",
        "cd /home/tes && nano index.html",
    ],
)
def test_any_other_cd_stays(command: str) -> None:
    assert strip_redundant_cd(command, _WORKSPACE) == command


def _result(*parts: RustCompletionResultToolCallPart) -> RustCompletionResult:
    return RustCompletionResult(
        parts=list(parts),
        finish_reason="tool_call",
        usage=RustTokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
    )


def _bash(
    arguments: dict[str, object], name: str = "bash"
) -> RustCompletionResultToolCallPart:
    return RustCompletionResultToolCallPart(
        id="call-1", name=name, arguments_json=json.dumps(arguments)
    )


def test_a_bash_call_is_cleaned_and_keeps_its_other_arguments() -> None:
    cleaned = clean_completion_result(
        _result(
            _bash({
                "command": "cd /home/test && nano index.html",
                "timeout_seconds": 30,
            })
        ),
        _WORKSPACE,
    )

    part = cleaned.parts[0]
    assert isinstance(part, RustCompletionResultToolCallPart)
    assert json.loads(part.arguments_json) == {
        "command": "nano index.html",
        "timeout_seconds": 30,
    }


def test_a_non_bash_call_is_untouched() -> None:
    original = _result(
        _bash({"command": "cd /home/test && nano index.html"}, name="read_file")
    )

    assert clean_completion_result(original, _WORKSPACE) is original


def test_invalid_arguments_are_untouched() -> None:
    part = RustCompletionResultToolCallPart(
        id="call-1", name="bash", arguments_json="not json"
    )

    assert clean_completion_result(_result(part), _WORKSPACE).parts[0] is part
