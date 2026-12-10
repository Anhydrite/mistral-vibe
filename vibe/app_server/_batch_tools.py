"""Batch tools for the PicoVibe agent.

These run in the app server as provided tools, so they need no harness change.
They cut round-trips and tokens: read several files at once, look at a file
skeleton before reading it, list matches with a glob, and apply several exact
edits to one file atomically.
"""

from __future__ import annotations

import difflib
from pathlib import Path
import re
from typing import Literal, NamedTuple

from pydantic import BaseModel, Field

MAX_FILE_BYTES = 48_000
MAX_TOTAL_BYTES = 120_000
MAX_INDEX_SYMBOLS = 200
_SKELETON_IMPORT_LIMIT = 40
_SKELETON_HEAD_LIMIT = 60
# A whole-file read above this many lines is the expensive case the skeleton
# exists to avoid: index first, then read the ranges that matter.
INDEX_FIRST_LINE_THRESHOLD = 200
# A skeleton is inlined on a wide read only while it is clearly smaller than
# the read it replaces; a bigger one would cost more than it saves.
_SKELETON_ATTACH_RATIO = 2
_SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    "target",
}

READ_FILES_TOOL_NAME = "read_files"
INDEX_TOOL_NAME = "index"
GLOB_TOOL_NAME = "glob"
MULTIEDIT_TOOL_NAME = "multiedit"

# The rule is stated once: both file-reading tools serve this same sentence, so
# the threshold cannot drift between them.
INDEX_FIRST_RULE = (
    "Index before you read. Any source file you have not opened yet that is "
    f"longer than {INDEX_FIRST_LINE_THRESHOLD} lines: call `index` first, then "
    "read only the ranges it points at. Reading such a file whole costs several "
    "times more context for the same answer."
)

READ_FILES_DESCRIPTION = f"""\
Read several files in one call. Use it instead of several `read_file` calls when
the files are independent. Paths are relative to the workspace or absolute
inside it. Each file is truncated to `max_lines` with a marker. Binary files
and unreadable paths are reported per file instead of failing the whole call.

{INDEX_FIRST_RULE} A read here that skips it comes back with the skeleton and
a reminder instead of staying silent. An explicit `max_lines` is your own
choice of how much to read, and returns no reminder."""

INDEX_DESCRIPTION = f"""\
Return a compact skeleton of a source file: imports and the signatures of its
classes, functions and methods, each with its line number.

{INDEX_FIRST_RULE} Supports Python, JavaScript, TypeScript, Go, Rust, Java,
C/C++ and Ruby; other files fall back to a head. Never returns the whole
file."""


GLOB_DESCRIPTION = """\
Find files by glob pattern inside the workspace, for example `**/*.py` or
`src/**/*.ts`. Excludes .git, virtualenvs, node_modules, caches and build
directories. Returns paths relative to the workspace, sorted."""

MULTIEDIT_DESCRIPTION = """\
Apply several exact string replacements to one file atomically. Provide the
edits in order; each `old_string` must match exactly once unless `replace_all`
is true. If any edit fails, no change is written. Prefer this over several
`edit` calls on the same file."""


class FileRead(BaseModel):
    path: str
    content: str | None = None
    error: str | None = None
    truncated: Literal[False] | int = False
    # Set when a wide read skipped `index`: the reminder, and the skeleton when
    # it is compact enough to cost less than the read it replaces.
    notice: str | None = None
    skeleton: str | None = None


class ReadFilesArgs(BaseModel):
    paths: list[str] = Field(min_length=1, description="Files to read")
    max_lines: int = Field(default=400, ge=1, le=5000, description="Line cap per file")


class ReadFilesResult(BaseModel):
    files: list[FileRead]
    bytes_read: int


class IndexArgs(BaseModel):
    path: str = Field(description="Source file to outline")


class IndexResult(BaseModel):
    path: str
    skeleton: str
    symbols: int


class GlobArgs(BaseModel):
    pattern: str = Field(description="Glob pattern relative to the workspace")
    path: str = Field(default=".", description="Directory to search from")
    max_results: int = Field(default=200, ge=1, le=2000)


class GlobResult(BaseModel):
    matches: list[str]
    truncated: bool


class EditOperation(BaseModel):
    old_string: str
    new_string: str
    replace_all: bool = False


class MultiEditArgs(BaseModel):
    file_path: str = Field(description="File to edit")
    edits: list[EditOperation] = Field(min_length=1)


class MultiEditResult(BaseModel):
    file: str
    edits_applied: int
    bytes_written: int
    # The changed lines, so the model does not re-read the file to learn what
    # landed. Bounded: a large diff would cost more than the re-read it saves.
    diff: str = ""
    warnings: list[str] = Field(default_factory=list)


def _within(cwd: Path, raw: str) -> Path:
    candidate = Path(raw).expanduser()
    path = (
        candidate.resolve() if candidate.is_absolute() else (cwd / candidate).resolve()
    )
    if path != cwd and cwd not in path.parents:
        raise ValueError(f"path escapes the workspace: {raw}")
    return path


class _Text(NamedTuple):
    text: str
    truncated: int | Literal[False]
    total_lines: int


def _read_text(path: Path, max_lines: int) -> _Text:
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise ValueError(f"file is larger than {MAX_FILE_BYTES} bytes: {path.name}")
    data = path.read_bytes()
    if b"\x00" in data[:8192]:
        raise ValueError(f"binary file: {path.name}")
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if len(lines) > max_lines:
        return _Text(
            text="\n".join(lines[:max_lines]),
            truncated=len(lines) - max_lines,
            total_lines=len(lines),
        )
    return _Text(text=text, truncated=False, total_lines=len(lines))


def _wide_read_notice(
    *, name: str, total_lines: int, lines_read: int, skeleton: str | None
) -> tuple[str, str | None]:
    reminder = (
        f"`{name}` has {total_lines} lines and was read without `index`. Call "
        "`index` on it first and read only the ranges you need"
    )
    reminder += (
        "; re-read it in full by passing `max_lines` explicitly."
        if lines_read < total_lines
        else "; pass `max_lines` explicitly if you really need every line."
    )
    return reminder, skeleton


def _attachable_skeleton(text: str, suffix: str, total_lines: int) -> str | None:
    skeleton, count = _skeleton(text, suffix)
    if not count:
        return None
    if len(skeleton.splitlines()) * _SKELETON_ATTACH_RATIO > total_lines:
        return None
    return skeleton


def run_read_files(
    args: ReadFilesArgs, *, cwd: Path, indexed: set[str] | None = None
) -> ReadFilesResult:
    out: list[FileRead] = []
    total = 0
    # An explicit cap is the agent's own choice of how much of the file it wants,
    # so only the default cap makes a wide read silent-until-now.
    explicit_cap = "max_lines" in args.model_fields_set
    for raw in args.paths:
        try:
            path = _within(cwd, raw)
            if not path.is_file():
                raise ValueError(f"no such file: {raw}")
            read = _read_text(path, args.max_lines)
            content = read.text
            total += len(content.encode("utf-8"))
            if total > MAX_TOTAL_BYTES:
                out.append(FileRead(path=raw, error="total read budget exceeded"))
                break
            file_read = FileRead(path=raw, content=content, truncated=read.truncated)
            if (
                not explicit_cap
                and read.total_lines > INDEX_FIRST_LINE_THRESHOLD
                and (indexed is None or str(path) not in indexed)
            ):
                notice, skeleton = _wide_read_notice(
                    name=path.name,
                    total_lines=read.total_lines,
                    lines_read=len(content.splitlines()),
                    skeleton=_attachable_skeleton(
                        read.text, path.suffix.lower(), read.total_lines
                    ),
                )
                file_read.notice = notice
                file_read.skeleton = skeleton
            out.append(file_read)
        except (OSError, ValueError) as exc:
            out.append(FileRead(path=raw, error=str(exc)))
    return ReadFilesResult(files=out, bytes_read=total)


_PY = re.compile(
    r"^(?P<indent>\s*)(?P<kw>class|def|async\s+def)\s+(?P<name>[A-Za-z_]\w*)"
)
_GENERIC = re.compile(
    r"^\s*(?:export\s+)?(?:pub\s+)?(?:async\s+)?"
    r"(?:class|interface|struct|enum|trait|impl|fn|func|function|def|type)\s+"
    r"(?P<name>[A-Za-z_$][\w$]*)"
)
_IMPORT = re.compile(r"^\s*(?:import|from|use|package|require|#include)\b")


def _skeleton(text: str, suffix: str) -> tuple[str, int]:
    lines = text.splitlines()
    symbols: list[str] = []
    count = 0
    for number, line in enumerate(lines, 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "#", "*", "/*")):
            continue
        matched = _PY.match(line) if suffix == ".py" else _GENERIC.match(line)
        is_import = bool(_IMPORT.match(line))
        if matched:
            symbols.append(f"{number:>5}  {line.rstrip()}")
            count += 1
        elif is_import and len(symbols) < _SKELETON_IMPORT_LIMIT:
            symbols.append(f"{number:>5}  {stripped[:160]}")
        if count >= MAX_INDEX_SYMBOLS:
            symbols.append("... (symbol limit reached)")
            break
    if not symbols:
        head = "\n".join(
            f"{i:>5}  {line}" for i, line in enumerate(lines[:_SKELETON_HEAD_LIMIT], 1)
        )
        return head + (
            "\n... (head only)" if len(lines) > _SKELETON_HEAD_LIMIT else ""
        ), 0
    return "\n".join(symbols), count


def run_index(
    args: IndexArgs, *, cwd: Path, indexed: set[str] | None = None
) -> IndexResult:
    path = _within(cwd, args.path)
    if not path.is_file():
        raise ValueError(f"no such file: {args.path}")
    read = _read_text(path, 20_000)
    skeleton, count = _skeleton(read.text, path.suffix.lower())
    if indexed is not None:
        indexed.add(str(path))
    return IndexResult(path=args.path, skeleton=skeleton, symbols=count)


def run_glob(args: GlobArgs, *, cwd: Path) -> GlobResult:
    base = _within(cwd, args.path)
    if not base.is_dir():
        raise ValueError(f"not a directory: {args.path}")
    matches: list[str] = []
    truncated = False
    for path in base.glob(args.pattern):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(cwd).parts
        if any(part in _SKIP_DIRS for part in rel_parts):
            continue
        matches.append(str(path.relative_to(cwd)))
        if len(matches) >= args.max_results:
            truncated = True
            break
    matches.sort()
    return GlobResult(matches=matches, truncated=truncated)


_MAX_DIFF_LINES = 40


def _diff_excerpt(before: str, after: str, path: str) -> str:
    """The changed lines of an edit, bounded to ``_MAX_DIFF_LINES``.

    A unified diff is what the model would have read the file back to obtain.
    Cutting it keeps a no-op or trivial edit from costing as much as the read.
    """
    lines = list(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile=path,
            tofile=path,
            n=1,
            lineterm="",
        )
    )
    if len(lines) > _MAX_DIFF_LINES:
        omitted = len(lines) - _MAX_DIFF_LINES
        lines = [*lines[:_MAX_DIFF_LINES], f"[diff truncated: {omitted} more lines]"]
    return "\n".join(lines)


def run_multiedit(args: MultiEditArgs, *, cwd: Path) -> MultiEditResult:
    path = _within(cwd, args.file_path)
    if not path.is_file():
        raise ValueError(f"no such file: {args.file_path}")
    text = path.read_text(encoding="utf-8")
    updated = text
    for index, edit in enumerate(args.edits, 1):
        occurrences = updated.count(edit.old_string)
        if occurrences == 0:
            raise ValueError(f"edit {index}: old_string not found")
        if occurrences > 1 and not edit.replace_all:
            raise ValueError(
                f"edit {index}: old_string matches {occurrences} times; "
                "add context or set replace_all"
            )
        updated = updated.replace(
            edit.old_string, edit.new_string, -1 if edit.replace_all else 1
        )
    path.write_text(updated, encoding="utf-8")
    warnings: list[str] = []
    if updated == text:
        warnings.append(
            "the edits leave the file unchanged (old_string and new_string are "
            "identical, or nothing was replaced); do not re-read it"
        )
    return MultiEditResult(
        file=args.file_path,
        edits_applied=len(args.edits),
        bytes_written=len(updated.encode("utf-8")),
        diff=_diff_excerpt(text, updated, args.file_path),
        warnings=warnings,
    )
