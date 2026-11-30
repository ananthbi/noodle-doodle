"""Provider configuration from the environment (docs/plan/backlog-m0-m1.md, "Env vars").

Extra vars beyond the brief (logged in docs/plan/coordination.md): PERSONA_INQUIRY_TEMPLATE_ID,
PERSONA_KYB_TEMPLATE_ID, PERSONA_WEBHOOK_SECRET, MIDDESK_API_KEY, MOCK_WEBHOOK_SECRET,
MOCK_VENDOR_PUBLIC_URL, VENDOR_TIMEOUT_S.
"""

from __future__ import annotations

from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Deterministic dev-only secret for mock webhooks. Refused outside ENV=local|test.
DEV_MOCK_WEBHOOK_SECRET = "whsec_ZGV2LW1vY2std2ViaG9vay1zZWNyZXQtbm90LXJlYWw="  # noqa: S105 - public dev value


class ProviderSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    env: Literal["local", "test", "sandbox", "prod"] = "local"
    vendor_mode: Literal["mock", "sandbox"] = "mock"
    mock_vendor_url: str = ""
    # Browser-facing base for hosted-flow / approve links in mock mode (compose: http://localhost:8900).
    mock_vendor_public_url: str = ""
    vendor_timeout_s: float = 5.0

    persona_api_key: SecretStr | None = None
    persona_inquiry_template_id: str = ""
    #: Persona KYB (business) inquiry template for CA corporations (registry, BN, UBO capture).
    persona_kyb_template_id: str = ""
    persona_webhook_secret: SecretStr | None = None
    opensanctions_api_key: SecretStr | None = None
    middesk_api_key: SecretStr | None = None
    paypal_client_id: SecretStr | None = None
    paypal_client_secret: SecretStr | None = None
    paypal_webhook_id: str = ""
    mock_webhook_secret: SecretStr | None = None

    @model_validator(mode="after")
    def _guard(self) -> ProviderSettings:
        if self.vendor_mode == "mock" and self.env == "prod":
            raise ValueError("VENDOR_MODE=mock is not allowed in ENV=prod")
        return self

    def mock_secret(self) -> str:
        if self.mock_webhook_secret is not None:
            return self.mock_webhook_secret.get_secret_value()
        if self.env in ("local", "test"):
            return DEV_MOCK_WEBHOOK_SECRET
        raise ValueError("MOCK_WEBHOOK_SECRET is required outside ENV=local|test")
