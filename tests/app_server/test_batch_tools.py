"""Batch tools: multiedit reports what landed, and a wide read points at `index`."""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.app_server._batch_tools import (
    INDEX_FIRST_LINE_THRESHOLD,
    EditOperation,
    IndexArgs,
    MultiEditArgs,
    ReadFilesArgs,
    run_index,
    run_multiedit,
    run_read_files,
)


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


def _long_module(tmp_path: Path, name: str = "service.py", defs: int = 80) -> Path:
    body = ["import os", ""]
    for i in range(defs):
        body.append(f"def handler_{i}(value):")
        body.append(f"    return value + {i}")
        body.append("")
    path = tmp_path / name
    path.write_text("\n".join(body), encoding="utf-8")
    return path


def test_a_wide_read_of_an_unindexed_file_returns_the_skeleton(tmp_path: Path) -> None:
    path = _long_module(tmp_path)
    assert (
        len(path.read_text(encoding="utf-8").splitlines()) > INDEX_FIRST_LINE_THRESHOLD
    )

    result = run_read_files(ReadFilesArgs(paths=[str(path)]), cwd=tmp_path)

    read = result.files[0]
    assert read.error is None
    assert read.notice is not None
    assert "index" in read.notice
    assert read.skeleton is not None
    assert "def handler_0(value):" in read.skeleton


def test_indexing_first_leaves_the_next_read_quiet(tmp_path: Path) -> None:
    path = _long_module(tmp_path)
    indexed: set[str] = set()

    skeleton = run_index(IndexArgs(path=str(path)), cwd=tmp_path, indexed=indexed)
    result = run_read_files(
        ReadFilesArgs(paths=[str(path)]), cwd=tmp_path, indexed=indexed
    )

    assert skeleton.symbols == 80
    assert result.files[0].notice is None
    assert result.files[0].skeleton is None


def test_an_explicit_line_cap_still_forces_the_whole_file(tmp_path: Path) -> None:
    path = _long_module(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()

    result = run_read_files(
        ReadFilesArgs(paths=[str(path)], max_lines=len(lines)), cwd=tmp_path
    )

    read = result.files[0]
    assert read.notice is None
    assert read.truncated is False
    assert read.content == path.read_text(encoding="utf-8")


def test_a_short_file_read_carries_no_reminder(tmp_path: Path) -> None:
    path = tmp_path / "small.py"
    path.write_text("def tiny():\n    return 1\n", encoding="utf-8")

    result = run_read_files(ReadFilesArgs(paths=[str(path)]), cwd=tmp_path)

    assert result.files[0].notice is None
    assert result.files[0].skeleton is None


def test_index_still_reports_symbols_with_their_line_numbers(tmp_path: Path) -> None:
    path = _long_module(tmp_path, defs=2)

    result = run_index(IndexArgs(path=str(path)), cwd=tmp_path)

    assert result.symbols == 2
    lines = result.skeleton.splitlines()
    assert lines[0].startswith("    1  import os")
    assert lines[-1].endswith("  def handler_1(value):")
