"""The composer rate disappears when no token arrived for one hundred ms."""

from __future__ import annotations

from e2e.app_server.context import stats_updated
from e2e.app_server.events import assistant_msg, turn_completed, turn_started, user_msg
from e2e.app_server.scenario import Timeline, advance

_event = stats_updated()
_event["params"]["stats"]["tokensPerSecond"] = 42.4

timeline: Timeline = [
    "hello\r",
    turn_started(),
    user_msg("hello"),
    assistant_msg("Hi there."),
    _event,
    advance(200),
    turn_completed(),
]
screen_contains = ("42.3k/200k",)
screen_excludes = ("42 tok/s",)
