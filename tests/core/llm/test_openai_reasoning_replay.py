from __future__ import annotations

from mistralai_vibe_local_harness.vibe.adapters.generic._model import LLMMessage, Role
from mistralai_vibe_local_harness.vibe.adapters.generic._openai_chat import (
    OpenAIAdapter,
)
from mistralai_vibe_local_harness.vibe.adapters.generic._provider import ProviderView


def _provider(field: str = "reasoning_content") -> ProviderView:
    return ProviderView(
        name="opencode-go",
        api_base="https://example.invalid/v1",
        reasoning_field_name=field,
    )


def _assistant(**extra: object) -> LLMMessage:
    return LLMMessage(
        role=Role.assistant,
        content="answer",
        reasoning_content="long thoughts",
        **extra,
    )


def test_openai_chat_does_not_replay_prior_reasoning() -> None:
    converted = OpenAIAdapter()._convert_messages(
        [_assistant()], _provider(), "deepseek-v4.1-flash"
    )

    assert converted[0]["content"] == "answer"
    assert "reasoning_content" not in converted[0]


def test_openai_chat_does_not_replay_renamed_reasoning() -> None:
    converted = OpenAIAdapter()._convert_messages(
        [_assistant()], _provider("reasoning"), "deepseek-v4.1-flash"
    )

    assert "reasoning" not in converted[0]
    assert "reasoning_content" not in converted[0]


def test_anthropic_still_gets_signed_thinking_blocks() -> None:
    message = _assistant(
        reasoning_payloads=[
            {"type": "thinking", "thinking": "signed", "signature": "sig"}
        ]
    )

    converted = OpenAIAdapter()._convert_messages(
        [message], _provider(), "anthropic/claude-sonnet"
    )

    assert converted[0]["thinking_blocks"] == [
        {"type": "thinking", "thinking": "signed", "signature": "sig"}
    ]
