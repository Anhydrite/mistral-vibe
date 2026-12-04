from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("mistralai_vibe_local_harness.vibe")

from mistralai_vibe_local_harness.protocol import (
    RustHookToolCall,
    RustPostToolCallHookInput,
    RustProvidedToolCall,
    RustRuntimeBuiltinToolCall,
    RustTextContentBlock,
    RustToolSuccessResult,
)
from mistralai_vibe_local_harness.vibe import HookContext, LocalRuntimeAdapterConfig
from vibe.app_server._progress_guard import (
    ProgressGuardState,
    call_signature,
    is_change,
    progress_guard_hook,
)


def _context() -> HookContext:
    return HookContext(
        config=LocalRuntimeAdapterConfig.at(cwd=Path("."), roots=(Path("."),)),
        messages=(),
        session_id="session-1",
    )


def _builtin(name: str, arguments: dict | None = None) -> RustHookToolCall:
    return RustHookToolCall(
        action_id="action-1",
        call_id="call-1",
        call=RustRuntimeBuiltinToolCall(name=name, arguments=arguments or {}),
    )


def _provided(tool_name: str) -> RustHookToolCall:
    return RustHookToolCall(
        action_id="action-1",
        call_id="call-1",
        call=RustProvidedToolCall(group_name="vibe", tool_name=tool_name, arguments={}),
    )


async def _run(handler, call: RustHookToolCall):
    result = RustToolSuccessResult(content=[RustTextContentBlock(text="ok")])
    return await handler(
        RustPostToolCallHookInput(tool_call=call, tool_result=result), _context()
    )


def _has_note(output) -> bool:
    return any(
        "<progress-guard>" in getattr(block, "text", "")
        for block in output.output.tool_result.content
    )


@pytest.mark.asyncio
async def test_nothing_fires_before_a_file_changes() -> None:
    handler = progress_guard_hook(ProgressGuardState())

    for _ in range(5):
        assert not _has_note(await _run(handler, _builtin("file_system.read_file")))


@pytest.mark.asyncio
async def test_one_repeat_is_noted_after_a_change() -> None:
    handler = progress_guard_hook(ProgressGuardState())
    await _run(handler, _builtin("file_system.write_file"))

    read = _builtin("file_system.read_file", {"path": "a.py"})
    assert not _has_note(await _run(handler, read))
    assert _has_note(await _run(handler, read))


@pytest.mark.asyncio
async def test_a_different_call_is_not_a_repeat() -> None:
    handler = progress_guard_hook(ProgressGuardState())
    await _run(handler, _builtin("file_system.write_file"))

    for path in ("a.py", "b.py", "c.py"):
        call = _builtin("file_system.read_file", {"path": path})
        assert not _has_note(await _run(handler, call))


@pytest.mark.asyncio
async def test_another_change_forgets_earlier_calls() -> None:
    handler = progress_guard_hook(ProgressGuardState())
    await _run(handler, _builtin("file_system.write_file"))
    read = _builtin("file_system.read_file", {"path": "a.py"})
    await _run(handler, read)
    await _run(handler, _builtin("file_system.edit"))

    assert not _has_note(await _run(handler, read))


@pytest.mark.asyncio
async def test_a_shell_redirect_counts_as_a_change() -> None:
    handler = progress_guard_hook(ProgressGuardState())
    await _run(handler, _builtin("file_system.bash", {"command": "cat > run.py"}))
    read = _builtin("file_system.read_file", {"path": "a.py"})

    assert not _has_note(await _run(handler, read))


@pytest.mark.asyncio
async def test_a_provided_multiedit_counts_as_a_change() -> None:
    handler = progress_guard_hook(ProgressGuardState())
    await _run(handler, _provided("multiedit"))
    read = _builtin("file_system.read_file", {"path": "a.py"})

    assert not _has_note(await _run(handler, read))


@pytest.mark.asyncio
async def test_the_guard_notes_at_most_twice() -> None:
    handler = progress_guard_hook(ProgressGuardState())
    await _run(handler, _builtin("file_system.write_file"))
    read = _builtin("file_system.read_file", {"path": "a.py"})

    notes = 0
    for _ in range(20):
        notes += _has_note(await _run(handler, read))

    assert notes == 2


def test_a_read_only_shell_command_is_not_a_change() -> None:
    assert not is_change("file_system.bash", {"command": "ls -la && grep x y"})
    assert not is_change("file_system.bash", {"command": "pytest -q 2>&1"})
    assert is_change("file_system.bash", {"command": "sed -i s/a/b/ f"})
    assert is_change("multiedit", {})


def test_signatures_separate_arguments() -> None:
    assert call_signature("read_file", {"path": "a"}) != call_signature(
        "read_file", {"path": "b"}
    )
