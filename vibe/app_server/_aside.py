"""`/btw`: one side question, answered outside the conversation's turn.

The question never enters the session's history and never reaches its tools:
it is a single utility completion on the session's own model, fed the
conversation the user is looking at, so the main agent can keep working while
it is answered. A model that is not reachable, or whose provider has no
credential, answers ``None`` and the client says so.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibe.app_server.models import (
    PublicEffectEntry,
    PublicHistoryEntry,
    PublicMessageEntry,
    TextContentBlock,
)
from vibe.app_server.protocol import SessionAsideParams
from vibe.core.config import ModelConfig, VibeConfigSchema
from vibe.core.llm.completion import CompletionTransport, complete_once
from vibe.core.prompts import UtilityPrompt
from vibe.core.telemetry.build_metadata import build_request_metadata
from vibe.core.telemetry.types import LaunchContext
from vibe.core.types import LLMMessage, Role
from vibe.observability.logging import logger
from vibe.utils.api_keys import resolve_api_key

if TYPE_CHECKING:
    from mistralai_vibe_local_harness.vibe import ProviderCredentialProvider

# Characters of conversation the side question reads: the tail of what the user
# is looking at, so a long session cannot blow the side request's context.
MAX_CONTEXT_CHARS = 60_000
# Characters one tool result contributes: the side question reads what the
# agent did, not every line of output it read.
MAX_TOOL_CHARS = 400


@dataclass(frozen=True, slots=True)
class AsideContext:
    config: VibeConfigSchema
    # The session's model; raises ValueError when it is gone from the config.
    model: Callable[[], ModelConfig]
    # The conversation the user sees, as the session's public history.
    history: Callable[[], Awaitable[Sequence[PublicHistoryEntry]]]
    launch_context: LaunchContext | None
    parent_session_id: str | None
    user_plan: str | None
    # The session's credential for a provider by name; None reads the API key.
    credentials: Callable[[str], ProviderCredentialProvider] | None = None


class AsideService:
    def __init__(self, context_getter: Callable[[], AsideContext]) -> None:
        self._context_getter = context_getter

    async def answer(self, params: SessionAsideParams) -> str | None:
        context = self._context_getter()
        config = context.config
        try:
            model = context.model()
        except ValueError:
            return None
        provider = next(
            (
                provider
                for provider in config.providers
                if provider.name == model.provider
            ),
            None,
        )
        if provider is None:
            return None
        credentials = (
            context.credentials(provider.name) if context.credentials else None
        )
        if (
            credentials is None
            and provider.api_key_env_var
            and not resolve_api_key(provider.api_key_env_var)
        ):
            return None

        try:
            entries = list(await context.history())
        except Exception as exc:
            logger.warning("Side question history read failed", exc_info=exc)
            entries = []
        messages = [
            LLMMessage(role=Role.system, content=UtilityPrompt.SIDE_QUESTION.read()),
            *conversation(entries),
            LLMMessage(role=Role.user, content=params.question),
        ]
        metadata = build_request_metadata(
            launch_context=context.launch_context,
            session_id=params.session_id,
            parent_session_id=context.parent_session_id,
            call_type="secondary_call",
            message_id=params.message_id,
            user_plan=context.user_plan,
        ).model_dump(exclude_none=True)
        try:
            result = await complete_once(
                provider=provider,
                model=model,
                messages=messages,
                temperature=None,
                max_tokens=None,
                metadata=metadata,
                transport=CompletionTransport.from_config(config),
                credentials=credentials,
            )
        except Exception as exc:
            logger.warning("Side question failed", exc_info=exc)
            return None
        answer = result.text.strip()
        return answer or None


def conversation(entries: Sequence[PublicHistoryEntry]) -> list[LLMMessage]:
    """The conversation as messages, oldest first, keeping its tail only.

    User and assistant turns keep their role, so the model reads the exchange
    it is being asked about; a tool call reads as the one line it left behind,
    since the side question has no tools of its own to inspect anything with.
    """
    messages: list[LLMMessage] = []
    for entry in entries:
        match entry:
            case PublicMessageEntry(role="user" | "assistant" as role):
                text = _message_text(entry)
                if text:
                    messages.append(
                        LLMMessage(
                            role=Role.user if role == "user" else Role.assistant,
                            content=text,
                        )
                    )
            case PublicEffectEntry():
                text = _effect_text(entry)
                if text:
                    messages.append(LLMMessage(role=Role.user, content=text))
            case _:
                continue
    return _tail(messages, MAX_CONTEXT_CHARS)


def _message_text(entry: PublicMessageEntry) -> str:
    return "\n".join(
        block.text for block in entry.content if isinstance(block, TextContentBlock)
    ).strip()


def _effect_text(entry: PublicEffectEntry) -> str:
    name = entry.detail.tool_name or entry.title or "tool"
    state = entry.state
    output = getattr(state, "output_text", "") or ""
    output = output.strip()
    if not output:
        return ""
    return f"[tool {name}]\n{output[:MAX_TOOL_CHARS]}"


def _tail(messages: list[LLMMessage], budget: int) -> list[LLMMessage]:
    kept: list[LLMMessage] = []
    total = 0
    for message in reversed(messages):
        length = len(message.content) if isinstance(message.content, str) else 0
        if kept and total + length > budget:
            break
        kept.append(message)
        total += length
    kept.reverse()
    return kept
