"""A fresh stats event shows its instantaneous rate in the composer title."""

from __future__ import annotations

from e2e.app_server.context import stats_updated
from e2e.app_server.events import assistant_msg, turn_completed, turn_started, user_msg
from e2e.app_server.scenario import Timeline

_event = stats_updated()
_event["params"]["stats"]["tokensPerSecond"] = 42.4

timeline: Timeline = [
    "hello\r",
    turn_started(),
    user_msg("hello"),
    assistant_msg("Hi there."),
    _event,
    turn_completed(),
]
screen_contains = ("42.3k/200k", "42 tok/s")
