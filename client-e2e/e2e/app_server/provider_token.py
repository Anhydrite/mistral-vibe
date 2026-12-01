"""Deterministic `/opencode` token responses shared by terminal scenarios."""

from __future__ import annotations

from typing import Any

METHODS = frozenset({"providerAuth/token/read", "providerAuth/token/write"})


def handshake(masked: str | None = "…3f9a") -> dict[str, Any]:
    """Answer the token read with `masked` and accept every write."""
    return {
        "providerAuth/token/read": {
            "token": {
                "provider": "opencode-go",
                "envVar": "OPENCODE_API_KEY",
                "envFilePath": "/home/e2e-user/.vibe/.env",
                "masked": masked,
            }
        },
        "providerAuth/token/write": {},
    }
