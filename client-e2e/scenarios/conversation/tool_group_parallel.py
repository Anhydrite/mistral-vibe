"""A group whose calls started together says they ran in parallel."""

from __future__ import annotations

from e2e.app_server.events import (
    AppServerEvent,
    assistant_msg,
    bash,
    turn_completed,
    turn_started,
    user_msg,
)
from e2e.app_server.scenario import Timeline, take_snapshot

_PROMPT = "run the slow checks at once"
_START = 1_787_593_260_000


def _timed(event: AppServerEvent, created_s: float, updated_s: float) -> AppServerEvent:
    """Stamp the event's entry with creation and update times, in seconds after the start."""
    entry = event["params"]["entry"]
    entry["createdAt"] = _START + int(created_s * 1_000)
    entry["updatedAt"] = _START + int(updated_s * 1_000)
    return event


# The three checks start together and end at their own pace, so the folded
# header says the calls ran in parallel instead of only counting them.
timeline: Timeline = [
    f"{_PROMPT}\r",
    turn_started(),
    user_msg(_PROMPT),
    _timed(bash("make lint", "ok"), 1, 2.1),
    _timed(bash("make test", "ok"), 1, 5.3),
    _timed(bash("make typecheck", "ok"), 1, 3.4),
    assistant_msg("All three checks pass."),
    turn_completed(),
    take_snapshot(),
]

screen_contains = ("⏵ Ran 3 commands in parallel · 4s",)
