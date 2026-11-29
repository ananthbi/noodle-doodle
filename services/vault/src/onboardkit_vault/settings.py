"""Vault settings. The vault is a separate trust boundary: it does not import onboardkit_core."""

from __future__ import annotations

import base64
import binascii
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDER_KEK = bytes(32)
_MIN_SECRET_CHARS = 32
# Mirrors the onboardkit_core dev defaults (the vault does not import core). Refused outside
# local/test so a deployed vault never accepts tokens signed with a key published in this repo.
_DEV_CALLER_SECRETS = frozenset(
    {
        "dev-vault-api-secret-change-me-000000000000",
        "dev-vault-worker-secret-change-me-0000000000",
    }
)


class VaultSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    # Required, no default: a missing ENV must not fail open into local mode (placeholder KEK).
    env: Literal["local", "test", "sandbox", "prod"]
    # Set by the Fly runtime; ENV=local|test together with it is refused.
    fly_app_name: str | None = None
    vault_database_url: str
    # Per-caller HS256 keys for `aud=vault` internal tokens (threat model T-V1). The api holds
    # only VAULT_API_SECRET and the worker only VAULT_WORKER_SECRET; the vault holds both and
    # derives the caller from the key that verified the token, so neither peer can mint a token
    # for the other. The internet-facing fetcher holds neither (ADR-0003).
    vault_api_secret: SecretStr
    vault_worker_secret: SecretStr
    # Local/test (and sandbox until the KMS adapter lands): base64 of 32 bytes. Refused in prod.
    dev_kek_b64: SecretStr | None = None
    max_value_chars: int = 4096

    @model_validator(mode="after")
    def _guard(self) -> VaultSettings:
        if self.env in ("local", "test") and self.fly_app_name:
            raise ValueError(f"ENV={self.env} is not allowed on Fly (FLY_APP_NAME is set)")
        keys = self.caller_keys()
        for caller, value in keys.items():
            name = f"VAULT_{caller.upper()}_SECRET"
            if len(value) < _MIN_SECRET_CHARS:
                raise ValueError(f"{name} must be at least {_MIN_SECRET_CHARS} characters")
            if value in _DEV_CALLER_SECRETS and self.env not in ("local", "test"):
                raise ValueError(f"{name} must not use the dev default in ENV={self.env}")
        if len(set(keys.values())) != len(keys):
            raise ValueError("VAULT_API_SECRET and VAULT_WORKER_SECRET must differ")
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

    def caller_keys(self) -> dict[str, str]:
        """Caller identity -> the HS256 key that caller signs vault tokens with."""
        return {
            "api": self.vault_api_secret.get_secret_value(),
            "worker": self.vault_worker_secret.get_secret_value(),
        }

    def dev_kek(self) -> bytes:
        assert self.dev_kek_b64 is not None  # noqa: S101 - enforced by the validator
        try:
            key = base64.b64decode(self.dev_kek_b64.get_secret_value(), validate=True)
        except binascii.Error as exc:
            raise ValueError("DEV_KEK_B64 must be base64") from exc
        if len(key) != 32:
            raise ValueError("DEV_KEK_B64 must decode to 32 bytes")
        return key
