"""The multiedit result tells the model what landed, without a re-read."""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.app_server._batch_tools import EditOperation, MultiEditArgs, run_multiedit


def _args(path: Path, *edits: tuple[str, str]) -> MultiEditArgs:
    return MultiEditArgs(
        file_path=str(path),
        edits=[EditOperation(old_string=old, new_string=new) for old, new in edits],
    )


def test_a_multiedit_returns_the_changed_lines(tmp_path: Path) -> None:
    path = tmp_path / "app.py"
    path.write_text("value = 1\nother = 2\n", encoding="utf-8")

    result = run_multiedit(_args(path, ("value = 1", "value = 3")), cwd=tmp_path)

    assert result.edits_applied == 1
    assert "-value = 1" in result.diff
    assert "+value = 3" in result.diff
    assert result.warnings == []


def test_a_no_op_multiedit_warns_and_shows_no_diff(tmp_path: Path) -> None:
    path = tmp_path / "app.py"
    path.write_text("value = 1\n", encoding="utf-8")

    result = run_multiedit(_args(path, ("value = 1", "value = 1")), cwd=tmp_path)

    assert result.diff == ""
    assert result.warnings
    assert "unchanged" in result.warnings[0]


def test_a_large_multiedit_diff_is_bounded(tmp_path: Path) -> None:
    path = tmp_path / "app.py"
    path.write_text("".join(f"line_{i} = {i}\n" for i in range(200)), encoding="utf-8")
    edits = [(f"line_{i} = {i}", f"changed_{i} = {i}") for i in range(100)]

    result = run_multiedit(_args(path, *edits), cwd=tmp_path)

    assert "[diff truncated:" in result.diff
    assert len(result.diff.splitlines()) <= 41


def test_a_missing_old_string_still_fails(tmp_path: Path) -> None:
    path = tmp_path / "app.py"
    path.write_text("value = 1\n", encoding="utf-8")

    with pytest.raises(ValueError, match="old_string not found"):
        run_multiedit(_args(path, ("missing", "x")), cwd=tmp_path)
