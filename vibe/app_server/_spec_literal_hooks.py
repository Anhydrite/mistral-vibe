"""Builtin post-tool hook that catches a dropped leading colon.

A request sometimes shows an Ex command with its leading ``:`` (``:%normal! @a``,
``:wq``) and a grader that compares the file byte for byte. The model tends to
write the shorter, also-valid spelling (``%normal! @a``, ``wq``), and prompt
text alone did not stop it: three of three trials lost the task on that one
character.

This hook appends a warning to a ``write_file`` result when the written content
contains a command the request showed with a leading ``:`` but without it. It
only fires on that exact relation (the bare token is present at the start of a
line), so prose colons and unrelated backticks do not trigger it. It never
blocks the write: the model reads the warning and fixes the file.
"""

from __future__ import annotations

from dataclasses import replace
import re

from mistralai_vibe_local_harness.protocol import (
    RustAlwaysHookSelector,
    RustHarnessHookBinding,
    RustPostToolCallHookInput,
    RustPostToolCallHookResult,
    RustPostToolCallOutput,
    RustRuntimeBuiltinToolCall,
    RustTextContentBlock,
    RustToolResult,
    RustToolSuccessResult,
)
from mistralai_vibe_local_harness.vibe import (
    CompiledHooks,
    HookContext,
    HookHandlers,
    PostToolCallHookHandler,
)

SPEC_LITERAL_HOOK_BINDING_ID = "builtin:spec-literals"
_WRITE_FILE_TOOL = "file_system.write_file"
_MAX_WARNED = 4
# An Ex command as the request writes it: ':' then a lowercase command name or
# a range/percent/checkpoint prefix. Uppercase after the colon is prose.
_COLON_COMMAND = re.compile(r"(?<![\w:]):([a-z%!][\w%!./-]*)")
# The same token at the start of a line, without its colon.
_LINE_START = re.compile(r"(?m)^[ \t]*{token}(?=[ \t]|$)")


def _user_text(messages: object) -> str:
    """Every text block the user sent, in order."""
    texts: list[str] = []
    for message in messages if isinstance(messages, tuple) else ():
        if getattr(message, "role", None) != "user":
            continue
        for block in getattr(message, "content", ()):
            if isinstance(block, RustTextContentBlock):
                texts.append(block.text)
    return "\n".join(texts)


def missing_colons(request: str, content: str) -> list[str]:
    """Commands the request writes with ``:`` that the file writes without it."""
    missing: list[str] = []
    seen: set[str] = set()
    for match in _COLON_COMMAND.finditer(request):
        token = match.group(1)
        literal = f":{token}"
        if literal in seen or literal in content:
            continue
        seen.add(literal)
        if re.search(_LINE_START.pattern.format(token=re.escape(token)), content):
            missing.append(literal)
        if len(missing) >= _MAX_WARNED:
            break
    return missing


def _warning(missing: list[str]) -> RustTextContentBlock:
    shown = ", ".join(f"`{literal}`" for literal in missing)
    return RustTextContentBlock(
        text=(
            "<spec-literals>\n"
            f"The request writes {shown} with a leading ':', which this file "
            "drops. A grader that compares the file to the request treats that "
            "as a different command. Write each line exactly as the request "
            "shows it, colon included, then re-check the file.\n"
            "</spec-literals>"
        )
    )


def _passthrough(tool_result: RustToolResult) -> RustPostToolCallHookResult:
    return RustPostToolCallHookResult(
        output=RustPostToolCallOutput(tool_result=tool_result)
    )


def spec_literal_hook() -> PostToolCallHookHandler:
    """The post-tool handler shared by every unified session."""

    async def handler(
        hook_input: RustPostToolCallHookInput, context: HookContext
    ) -> RustPostToolCallHookResult:
        tool_result = hook_input.tool_result
        call = hook_input.tool_call.call
        if not isinstance(call, RustRuntimeBuiltinToolCall):
            return _passthrough(tool_result)
        if call.name != _WRITE_FILE_TOOL:
            return _passthrough(tool_result)
        if not isinstance(tool_result, RustToolSuccessResult):
            return _passthrough(tool_result)
        content = call.arguments.get("content")
        if not isinstance(content, str):
            return _passthrough(tool_result)
        missing = missing_colons(_user_text(context.messages), content)
        if not missing:
            return _passthrough(tool_result)
        return RustPostToolCallHookResult(
            output=RustPostToolCallOutput(
                tool_result=tool_result.model_copy(
                    update={"content": [*tool_result.content, _warning(missing)]}
                )
            )
        )

    return handler


def spec_literal_hook_handlers() -> HookHandlers:
    """The Host-global builtin registry payload for the literal check."""
    return HookHandlers(
        post_tool_call={SPEC_LITERAL_HOOK_BINDING_ID: spec_literal_hook()}
    )


def merge_spec_literal_hook(hooks: CompiledHooks) -> CompiledHooks:
    """Bind the literal-check hook point on a session's Core.

    Same rule as the AGENTS.md builtin: the handler is Host-global, only the
    binding rides the session, and the order follows the last existing one.
    """
    binding = RustHarnessHookBinding(
        id=SPEC_LITERAL_HOOK_BINDING_ID,
        point="post_tool_call",
        order=max((binding.order for binding in hooks.bindings), default=-1) + 1,
        selector=RustAlwaysHookSelector(),
    )
    return replace(hooks, bindings=(*hooks.bindings, binding))


__all__ = [
    "SPEC_LITERAL_HOOK_BINDING_ID",
    "merge_spec_literal_hook",
    "missing_colons",
    "spec_literal_hook",
    "spec_literal_hook_handlers",
]
