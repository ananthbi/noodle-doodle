"""Fetcher settings. The fetcher holds no secrets except its own internal-token key (ADR-0003).

FETCHER_INTERNAL_SECRET verifies `aud=fetcher` tokens and is shared only with the worker. It is
deliberately distinct from the vault keys (VAULT_API_SECRET, VAULT_WORKER_SECRET): this service
parses untrusted web content, so it must never hold a key that can mint tokens another service
accepts.
"""

from __future__ import annotations

from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class FetcherSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    # Required, no default: a missing ENV must not fail open into local mode (fixtures).
    env: Literal["local", "test", "sandbox", "prod"]
    # Set by the Fly runtime; ENV=local|test together with it is refused.
    fly_app_name: str | None = None
    fetcher_internal_secret: SecretStr
    # Offline mode: serve reference-prototype/fixtures/sites.json; local/test only.
    fetcher_fixtures: str | None = None

    max_bytes: int = 1_048_576
    max_text_chars: int = 20_000
    max_redirects: int = 3
    total_timeout_s: float = 8.0
    connect_timeout_s: float = 3.0
    allowed_ports: frozenset[int] = frozenset({80, 443})

    @model_validator(mode="after")
    def _guard(self) -> FetcherSettings:
        if self.fetcher_fixtures and self.env not in ("local", "test"):
            raise ValueError("FETCHER_FIXTURES is only allowed with ENV=local|test")
        if self.env in ("local", "test") and self.fly_app_name:
            raise ValueError(f"ENV={self.env} is not allowed on Fly (FLY_APP_NAME is set)")
        if len(self.fetcher_internal_secret.get_secret_value()) < 32:
            raise ValueError("FETCHER_INTERNAL_SECRET must be at least 32 characters")
        return self
