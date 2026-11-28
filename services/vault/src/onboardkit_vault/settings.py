"""Vault settings. The vault is a separate trust boundary: it does not import onboardkit_core."""

from __future__ import annotations

import base64
import binascii
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDER_KEK = bytes(32)


class VaultSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    # Required, no default: a missing ENV must not fail open into local mode (placeholder KEK).
    env: Literal["local", "test", "sandbox", "prod"]
    # Set by the Fly runtime; ENV=local|test together with it is refused.
    fly_app_name: str | None = None
    vault_database_url: str
    # HS256 key for `aud=vault` internal tokens. Held by vault, api and worker only; the
    # internet-facing fetcher never has it (ADR-0003), so it cannot impersonate the worker here.
    vault_internal_secret: SecretStr
    # Local/test (and sandbox until the KMS adapter lands): base64 of 32 bytes. Refused in prod.
    dev_kek_b64: SecretStr | None = None
    max_value_chars: int = 4096

    @model_validator(mode="after")
    def _guard(self) -> VaultSettings:
        if self.env in ("local", "test") and self.fly_app_name:
            raise ValueError(f"ENV={self.env} is not allowed on Fly (FLY_APP_NAME is set)")
        if len(self.vault_internal_secret.get_secret_value()) < 32:
            raise ValueError("VAULT_INTERNAL_SECRET must be at least 32 characters")
        if self.dev_kek_b64 is None:
            raise ValueError("DEV_KEK_B64 is required until a KMS adapter is configured")
        if self.env == "prod":
            raise ValueError("DEV_KEK_B64 must not be used in ENV=prod; configure a KMS adapter")
        kek = self.dev_kek()
        if kek == PLACEHOLDER_KEK and self.env not in ("local", "test"):
            raise ValueError(
                "the all-zero placeholder DEV_KEK_B64 is only allowed in ENV=local|test"
            )
        return self

    def dev_kek(self) -> bytes:
        assert self.dev_kek_b64 is not None  # noqa: S101 - enforced by the validator
        try:
            key = base64.b64decode(self.dev_kek_b64.get_secret_value(), validate=True)
        except binascii.Error as exc:
            raise ValueError("DEV_KEK_B64 must be base64") from exc
        if len(key) != 32:
            raise ValueError("DEV_KEK_B64 must decode to 32 bytes")
        return key
