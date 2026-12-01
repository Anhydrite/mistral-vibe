"""`/opencode` opens on the stored token's last four characters."""

from __future__ import annotations

from e2e.app_server.provider_token import METHODS, handshake as token_handshake
from e2e.app_server.scenario import Timeline, take_snapshot

handshake = token_handshake()
request_methods = METHODS
screen_contains = ("OpenCode Go token", "Stored: …3f9a", "OPENCODE_API_KEY")
timeline: Timeline = ["/opencode\r", take_snapshot()]
