from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("mistralai_vibe_local_harness.vibe")

from mistralai_vibe_local_harness.protocol import (
    RustHookToolCall,
    RustPostToolCallHookInput,
    RustRuntimeBuiltinToolCall,
    RustTextContentBlock,
    RustToolSuccessResult,
    RustUserMessage,
)
from mistralai_vibe_local_harness.vibe import HookContext, LocalRuntimeAdapterConfig
from vibe.app_server._spec_literal_hooks import missing_colons, spec_literal_hook

_REQUEST = """
  - Your script must contain ONLY the following allowed commands:
      + Macro execution: :%normal! @a, :%normal! @b, :%normal! @c
      + Exit: :wq or :x
"""


def test_commands_written_bare_are_reported() -> None:
    content = "%normal! @a\n%normal! @b\nwq\n"

    assert missing_colons(_REQUEST, content) == [":%normal!", ":wq"]


def test_commands_written_with_colon_are_not_reported() -> None:
    content = ":%normal! @a\n:%normal! @b\n:wq\n"

    assert missing_colons(_REQUEST, content) == []


def test_prose_colons_and_unrelated_tokens_do_not_fire() -> None:
    content = "Note: this file has no commands.\n"

    assert missing_colons("Note: only :%normal! matters", content) == []


def test_a_comment_line_does_not_look_like_the_command() -> None:
    content = "# %normal! @a is mentioned here\n"

    # The bare token is not at the start of a line, so there is nothing to warn
    # about: the file never used the command.
    assert missing_colons(_REQUEST, content) == []


@pytest.mark.asyncio
async def test_the_hook_appends_a_warning_to_the_write_result() -> None:
    request = RustUserMessage(content=[RustTextContentBlock(text=_REQUEST)])
    context = HookContext(
        config=LocalRuntimeAdapterConfig.at(cwd=Path("."), roots=(Path("."),)),
        messages=(request,),
        session_id="session-1",
    )
    call = RustHookToolCall(
        action_id="action-1",
        call_id="call-1",
        call=RustRuntimeBuiltinToolCall(
            name="file_system.write_file",
            arguments={"path": "apply.vim", "content": "%normal! @a\nwq\n"},
        ),
    )
    result = RustToolSuccessResult(content=[RustTextContentBlock(text="written")])

    output = await spec_literal_hook()(
        RustPostToolCallHookInput(tool_call=call, tool_result=result), context
    )

    texts = [block.text for block in output.output.tool_result.content]
    assert any("leading ':'" in text for text in texts)


@pytest.mark.asyncio
async def test_the_hook_leaves_a_correct_write_alone() -> None:
    request = RustUserMessage(content=[RustTextContentBlock(text=_REQUEST)])
    context = HookContext(
        config=LocalRuntimeAdapterConfig.at(cwd=Path("."), roots=(Path("."),)),
        messages=(request,),
        session_id="session-1",
    )
    call = RustHookToolCall(
        action_id="action-1",
        call_id="call-1",
        call=RustRuntimeBuiltinToolCall(
            name="file_system.write_file",
            arguments={"path": "apply.vim", "content": ":%normal! @a\n:wq\n"},
        ),
    )
    result = RustToolSuccessResult(content=[RustTextContentBlock(text="written")])

    output = await spec_literal_hook()(
        RustPostToolCallHookInput(tool_call=call, tool_result=result), context
    )

    assert output.output.tool_result == result
