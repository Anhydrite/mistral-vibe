"""With no stored token, `/opencode` says so and shows the paste placeholder."""

from __future__ import annotations

from e2e.app_server.provider_token import METHODS, handshake as token_handshake
from e2e.app_server.scenario import Timeline

handshake = token_handshake(masked=None)
request_methods = METHODS
screen_contains = ("OpenCode Go token", "No token stored", "paste the token")
timeline: Timeline = ["/opencode\r"]
