"""A /model pick typed during a turn is queued whole, so no write is held and no level is refused."""

from __future__ import annotations

from e2e.app_server.events import assistant_msg, turn_started, user_msg
from e2e.app_server.scenario import Timeline

_REASON = "This configuration fixes the thinking level"

# The saved model write parks; the session-only level write is refused.
handshake = {
    "config/model/write": [
        {"status": "pending"},
        {"error": {"code": "invalid_params", "message": _REASON}},
    ]
}

timeline: Timeline = [
    "first\r",
    turn_started(),
    user_msg("first"),
    assistant_msg("Working on it."),
    {"release": 4},
    "/model\r",
    "\x1b[B",
    "\r",
    "s",
]

screen_contains = ("Queued — it runs when the current turn ends.",)
screen_excludes = ("Failed to apply: model",)
