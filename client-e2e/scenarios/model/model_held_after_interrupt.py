"""Esc does not end the turn on the server, so /model typed during it stays queued."""

from __future__ import annotations

from e2e.app_server.events import assistant_msg, turn_started, user_msg
from e2e.app_server.scenario import Timeline

handshake = {"config/model/write": {"status": "pending"}}

timeline: Timeline = [
    "first\r",
    turn_started(),
    user_msg("first"),
    assistant_msg("Working on it."),
    {"release": 4},
    "/model\r",
    "\x1b[B",
    "\r",
    "\r",
    "\x1b",
]

screen_contains = ("Queued — it runs when the current turn ends.",)
screen_excludes = ("Applied:", "Failed to apply")
