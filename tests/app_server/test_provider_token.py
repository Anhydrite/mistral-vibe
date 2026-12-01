"""`providerAuth/token/read|write`: a provider token, masked on read, keyring-backed."""

from __future__ import annotations

import pytest

from vibe.app_server import _provider_token
from vibe.core.config import DEFAULT_PROVIDERS


def _provider(name: str = "opencode-go"):
    return _provider_token.provider_by_name(DEFAULT_PROVIDERS, name)


def test_the_opencode_provider_reads_its_key_from_the_environment() -> None:
    provider = _provider()

    assert provider.api_key_env_var == "OPENCODE_API_KEY"


def test_an_unknown_or_keeless_provider_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown provider: nope"):
        _provider("nope")

    with pytest.raises(ValueError, match="takes no API token"):
        _provider("llamacpp")


def test_read_masks_the_stored_token_to_its_last_four_characters() -> None:
    view = _provider_token.read_token(
        _provider(), environ={"OPENCODE_API_KEY": "oc_sk_1234567890abcd"}
    )

    assert view.masked == "…abcd"
    assert view.env_var == "OPENCODE_API_KEY"
    assert view.env_file_path.endswith(".env")


def test_read_reports_no_mask_when_the_token_is_unset() -> None:
    assert _provider_token.read_token(_provider(), environ={}).masked is None


def test_a_short_token_reveals_nothing() -> None:
    assert _provider_token.mask("abc") == "…"


def test_write_stores_the_trimmed_token(monkeypatch: pytest.MonkeyPatch) -> None:
    stored: list[str] = []
    monkeypatch.setattr(
        _provider_token,
        "persist_api_key",
        lambda _, token: stored.append(token) or "completed",
    )

    _provider_token.write_token(_provider(), "  oc_sk_token  ")

    assert stored == ["oc_sk_token"]


def test_write_with_an_empty_token_clears_the_stored_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cleared: list[str] = []
    monkeypatch.setattr(
        _provider_token,
        "remove_api_key",
        lambda provider: cleared.append(provider.name),
    )

    _provider_token.write_token(_provider(), "   ")

    assert cleared == ["opencode-go"]


def test_a_failed_persist_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        _provider_token, "persist_api_key", lambda *_: "save_error:disk full"
    )

    with pytest.raises(ValueError, match="could not save the token"):
        _provider_token.write_token(_provider(), "oc_sk_token")
