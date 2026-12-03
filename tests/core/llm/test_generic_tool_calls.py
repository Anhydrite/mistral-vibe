from __future__ import annotations

from typing import Any

from mistralai_vibe_local_harness.vibe.adapters.generic._openai_chat import (
    OpenAIAdapter,
)
from mistralai_vibe_local_harness.vibe.adapters.generic._provider import ProviderView
from vibe.core.types import ToolCall

_PROVIDER = ProviderView(name="opencode-go", api_base="https://example.test/v1")


def test_a_streamed_tool_call_with_a_null_type_is_a_function_call() -> None:
    # Some OpenAI-compatible providers (OpenCode Go, at least) send an explicit
    # null for a tool call's type instead of "function" or leaving it out.
    delta: dict[str, Any] = {
        "choices": [
            {
                "index": 0,
                "delta": {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_1",
                            "type": None,
                            "function": {
                                "name": "bash",
                                "arguments": '{"command":"ls"}',
                            },
                        }
                    ],
                },
                "finish_reason": None,
            }
        ]
    }

    message = OpenAIAdapter().parse_response(delta, _PROVIDER).message

    [call] = message.tool_calls or []
    assert call.type == "function"
    assert call.id == "call_1"
    assert call.function.name == "bash"
    assert call.function.arguments == '{"command":"ls"}'


def test_a_persisted_tool_call_with_a_null_type_is_a_function_call() -> None:
    call = ToolCall.model_validate({
        "id": "call_1",
        "type": None,
        "function": {"name": "bash", "arguments": "{}"},
    })

    assert call.type == "function"
