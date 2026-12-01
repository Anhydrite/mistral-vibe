"""`providerAuth/token/read|write`: one provider's API token, masked on read."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import os

from vibe.app_server.protocol import ProviderTokenView
from vibe.core.config import ProviderConfig
from vibe.core.paths import GLOBAL_ENV_FILE
from vibe.setup.auth.api_key_persistence import persist_api_key, remove_api_key

# Below this length a masked token would show more than it hides.
_MASK_FROM = 8


def provider_by_name(providers: Iterable[ProviderConfig], name: str) -> ProviderConfig:
    """The configured provider `name`; it must read its key from the environment."""
    provider = next((it for it in providers if it.name == name), None)
    if provider is None:
        raise ValueError(f"unknown provider: {name}")
    if not provider.api_key_env_var:
        raise ValueError(f"provider {name} takes no API token")
    return provider


def read_token(
    provider: ProviderConfig, environ: Mapping[str, str] | None = None
) -> ProviderTokenView:
    """The provider's token state: its variable, the env file, the stored mask."""
    env_var = provider.api_key_env_var
    value = (os.environ if environ is None else environ).get(env_var, "")
    return ProviderTokenView(
        provider=provider.name,
        env_var=env_var,
        env_file_path=str(GLOBAL_ENV_FILE.path),
        masked=mask(value),
    )


def write_token(provider: ProviderConfig, token: str | None) -> None:
    """Store `token` for `provider`, or clear the stored one when it is empty."""
    token = (token or "").strip()
    if not token:
        remove_api_key(provider)
        return
    status = persist_api_key(provider, token)
    if status != "completed":
        raise ValueError(f"could not save the token: {status}")


def mask(value: str) -> str | None:
    """The last four characters of `value`, or None when it is unset."""
    value = value.strip()
    if not value:
        return None
    if len(value) < _MASK_FROM:
        return "…"
    return f"…{value[-4:]}"
