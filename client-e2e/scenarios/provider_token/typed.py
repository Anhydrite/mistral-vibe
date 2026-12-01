"""A token typed into `/opencode` renders as bullets, never as text."""

from __future__ import annotations

from e2e.app_server.provider_token import METHODS, handshake as token_handshake
from e2e.app_server.scenario import Timeline, take_snapshot

handshake = token_handshake()
request_methods = METHODS
screen_contains = ("OpenCode Go token", "••••••••")
screen_excludes = ("oc_sk_new_secret",)
timeline: Timeline = ["/opencode\r", "oc_sk_new_secret", take_snapshot()]
