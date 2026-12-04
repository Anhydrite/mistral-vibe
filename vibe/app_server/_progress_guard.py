"""Builtin post-tool hook that points out a repeated, redundant check.

The model tends to re-run a call it already made since it last changed a file:
the same test command, the same read of the same file, the same probe. The
result cannot differ, but each repeat costs a full model call, and on
verification-heavy tasks those repeats were most of the wall clock.

This hook keeps, per session, the signatures of the calls made since the last
file change. When the same call comes back a second time it appends one
``<progress-guard>`` note to that call's result naming the repetition. A file
change resets the record, so genuine iteration is never questioned, and the
note never fails or blocks a call.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
import re

from mistralai_vibe_local_harness.protocol import (
    RustAlwaysHookSelector,
    RustHarnessHookBinding,
    RustPostToolCallHookInput,
    RustPostToolCallHookResult,
    RustPostToolCallOutput,
    RustProvidedToolCall,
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

PROGRESS_GUARD_HOOK_BINDING_ID = "builtin:progress-guard"
# Builtin tools that write files.
_MUTATING_BUILTINS = frozenset({"file_system.write_file", "file_system.edit"})
# Provided tools that write files.
_MUTATING_PROVIDED = frozenset({"multiedit", "apply_patch"})
# A shell command that writes files is a change, not a check.
_MUTATING_SHELL = re.compile(
    r"(?:^|[;&|]\s*)(?:sed\s+-i|tee|mv|cp|rm|touch|dd|truncate|install|chmod)\b"
    r"|>>?\s*(?!&)\S"
)
# Repeated calls after the last change needed before a note.
_REPEAT_LIMIT = 1
_MAX_NUDGES = 2
# The longest argument fragment a signature keeps; enough to tell calls apart.
_SIGNATURE_CHARS = 400


@dataclass
class _SessionProgress:
    """The per-session record the guard keys off."""

    changed: bool = False
    signatures: set[str] = field(default_factory=set)
    repeats: int = 0
    nudges: int = 0


@dataclass
class ProgressGuardState:
    """The guards a process keeps, one per session."""

    sessions: dict[str, _SessionProgress] = field(default_factory=dict)

    def session(self, session_id: str) -> _SessionProgress:
        return self.sessions.setdefault(session_id, _SessionProgress())


def _call_name(call: object) -> str | None:
    """What the model called, for either builtin or provided calls."""
    if isinstance(call, RustRuntimeBuiltinToolCall):
        return str(call.name)
    if isinstance(call, RustProvidedToolCall):
        return call.tool_name
    return None


def _shell_writes(arguments: object) -> bool:
    """Whether a shell call's command writes something."""
    if not isinstance(arguments, dict):
        return False
    for key in ("command", "cmd", "script"):
        value = arguments.get(key)
        if isinstance(value, str) and _MUTATING_SHELL.search(value):
            return True
    return False


def is_change(name: str | None, arguments: object) -> bool:
    """Whether this call is expected to have changed a file."""
    if name in _MUTATING_BUILTINS or name in _MUTATING_PROVIDED:
        return True
    if name in {"bash", "file_system.bash"}:
        return _shell_writes(arguments)
    return False


def call_signature(name: str | None, arguments: object) -> str:
    """A stable key for "the same call again", bounded in size."""
    try:
        encoded = json.dumps(arguments, sort_keys=True, default=str)
    except (TypeError, ValueError):
        encoded = repr(arguments)
    return f"{name}:{encoded[:_SIGNATURE_CHARS]}"


def _note() -> RustTextContentBlock:
    return RustTextContentBlock(
        text=(
            "<progress-guard>\n"
            "This call is a repeat of one you already made since the last change "
            "to a file, so its result is the same as before. Do not run it again: "
            "make the next change the task still needs, or send your final answer "
            "if nothing is left to change.\n"
            "</progress-guard>"
        )
    )


def _passthrough(tool_result: RustToolResult) -> RustPostToolCallHookResult:
    return RustPostToolCallHookResult(
        output=RustPostToolCallOutput(tool_result=tool_result)
    )


def progress_guard_hook(state: ProgressGuardState) -> PostToolCallHookHandler:
    """The post-tool handler shared by every unified session."""

    async def handler(
        hook_input: RustPostToolCallHookInput, context: HookContext
    ) -> RustPostToolCallHookResult:
        tool_result = hook_input.tool_result
        call = hook_input.tool_call.call
        name = _call_name(call)
        arguments = getattr(call, "arguments", None)
        session = state.session(context.session_id or "")
        if is_change(name, arguments):
            session.changed = True
            session.signatures.clear()
            session.repeats = 0
            return _passthrough(tool_result)
        if not session.changed or session.nudges >= _MAX_NUDGES:
            return _passthrough(tool_result)
        signature = call_signature(name, arguments)
        if signature not in session.signatures:
            session.signatures.add(signature)
            return _passthrough(tool_result)
        session.repeats += 1
        if session.repeats < _REPEAT_LIMIT:
            return _passthrough(tool_result)
        if not isinstance(tool_result, RustToolSuccessResult):
            return _passthrough(tool_result)
        session.nudges += 1
        session.repeats = 0
        return RustPostToolCallHookResult(
            output=RustPostToolCallOutput(
                tool_result=tool_result.model_copy(
                    update={"content": [*tool_result.content, _note()]}
                )
            )
        )

    return handler


def progress_guard_hook_handlers() -> HookHandlers:
    """The Host-global builtin registry payload for the progress guard."""
    return HookHandlers(
        post_tool_call={
            PROGRESS_GUARD_HOOK_BINDING_ID: progress_guard_hook(ProgressGuardState())
        }
    )


def merge_progress_guard_hook(hooks: CompiledHooks) -> CompiledHooks:
    """Bind the progress-guard hook point on a session's Core."""
    binding = RustHarnessHookBinding(
        id=PROGRESS_GUARD_HOOK_BINDING_ID,
        point="post_tool_call",
        order=max((binding.order for binding in hooks.bindings), default=-1) + 1,
        selector=RustAlwaysHookSelector(),
    )
    return replace(hooks, bindings=(*hooks.bindings, binding))


__all__ = [
    "PROGRESS_GUARD_HOOK_BINDING_ID",
    "ProgressGuardState",
    "call_signature",
    "is_change",
    "merge_progress_guard_hook",
    "progress_guard_hook",
    "progress_guard_hook_handlers",
]
