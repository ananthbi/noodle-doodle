"""Select provider implementations from `VENDOR_MODE`.

* `mock` + `MOCK_VENDOR_URL` set (compose, E2E): the real HTTP adapters pointed at the mock vendor
  server, so adapter code runs end to end. Mock webhooks: Persona-Signature / Standard Webhooks with
  `MOCK_WEBHOOK_SECRET`.
* `mock` without `MOCK_VENDOR_URL` (unit tests): in-process deterministic mocks, no network.
* `sandbox`: real vendor sandboxes; missing keys fail at startup (Middesk is optional: without
  a key, KYB calls fail closed with `vendor_unavailable`).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx

from onboardkit_policy import CheckResult
from onboardkit_providers.errors import VendorUnavailableError
from onboardkit_providers.http import VendorHttpClient
from onboardkit_providers.middesk import MiddeskKyb
from onboardkit_providers.mocks import MockKyb, MockKyc, MockPayments, MockSanctions
from onboardkit_providers.models import KybRef, KybSubject
from onboardkit_providers.opensanctions import OpenSanctionsScreening
from onboardkit_providers.paypal import PayPalPayments
from onboardkit_providers.persona import PersonaKyc, persona_headers
from onboardkit_providers.protocols import (
    KybProvider,
    KycProvider,
    PaymentsProvider,
    SanctionsProvider,
)
from onboardkit_providers.settings import ProviderSettings

PERSONA_API = "https://api.withpersona.com"
PERSONA_HOSTED = "https://inquiry.withpersona.com"
OPENSANCTIONS_API = "https://api.opensanctions.org"
MIDDESK_SANDBOX_API = "https://api-sandbox.middesk.com"
PAYPAL_SANDBOX_API = "https://api-m.sandbox.paypal.com"


class ProviderConfigError(ValueError):
    pass


class UnconfiguredKyb:
    name = "middesk"

    async def verify(self, subject: KybSubject) -> KybRef:
        raise VendorUnavailableError(self.name, "create_business", "MIDDESK_API_KEY not set")

    async def get_result(self, business_id: str) -> CheckResult:
        raise VendorUnavailableError(self.name, "get_business", "MIDDESK_API_KEY not set")


@dataclass
class Providers:
    mode: str
    kyc: KycProvider
    sanctions: SanctionsProvider
    kyb: KybProvider
    payments: PaymentsProvider
    _clients: list[VendorHttpClient] = field(default_factory=list)

    async def aclose(self) -> None:
        for client in self._clients:
            await client.aclose()


def _secret(value: object, name: str) -> str:
    get = getattr(value, "get_secret_value", None)
    if get is None:
        raise ProviderConfigError(f"{name} is required for VENDOR_MODE=sandbox")
    secret = str(get())
    if not secret:
        raise ProviderConfigError(f"{name} is required for VENDOR_MODE=sandbox")
    return secret


def build_providers(
    settings: ProviderSettings | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Providers:
    s = settings or ProviderSettings()
    timeout = httpx.Timeout(s.vendor_timeout_s, connect=min(2.0, s.vendor_timeout_s))

    def client(vendor: str, base: str, headers: dict[str, str] | None = None) -> VendorHttpClient:
        return VendorHttpClient(vendor, base, headers=headers, timeout=timeout, transport=transport)

    if s.vendor_mode == "mock" and not s.mock_vendor_url:
        secret = s.mock_secret()
        return Providers("mock", MockKyc(secret), MockSanctions(), MockKyb(), MockPayments(secret))

    if s.vendor_mode == "mock":
        base = s.mock_vendor_url.rstrip("/")
        public = (s.mock_vendor_public_url or base).rstrip("/")
        secret = s.mock_secret()
        persona_c = client(
            "persona", f"{base}/persona", {**persona_headers(), "Authorization": "Bearer mock"}
        )
        os_c = client("opensanctions", f"{base}/opensanctions", {"Authorization": "ApiKey mock"})
        mid_c = client("middesk", f"{base}/middesk", {"Authorization": "Bearer mock"})
        pp_c = client("paypal", f"{base}/paypal")
        payments = PayPalPayments(
            pp_c,
            client_id="mock",
            client_secret="mock",  # noqa: S106 - mock server accepts any credentials
            webhook_scheme="standard",
            webhook_secret=secret,
        )
        pp_c.set_auth_headers(payments.auth_headers)
        return Providers(
            "mock",
            PersonaKyc(
                persona_c,
                template_id="itmpl_mock",
                hosted_base_url=f"{public}/persona",
                webhook_secret=secret,
            ),
            OpenSanctionsScreening(os_c),
            MiddeskKyb(mid_c),
            payments,
            [persona_c, os_c, mid_c, pp_c],
        )

    persona_key = _secret(s.persona_api_key, "PERSONA_API_KEY")
    if not s.persona_inquiry_template_id:
        raise ProviderConfigError("PERSONA_INQUIRY_TEMPLATE_ID is required for VENDOR_MODE=sandbox")
    if not s.paypal_webhook_id:
        raise ProviderConfigError("PAYPAL_WEBHOOK_ID is required for VENDOR_MODE=sandbox")
    persona_c = client(
        "persona", PERSONA_API, {**persona_headers(), "Authorization": f"Bearer {persona_key}"}
    )
    os_key = _secret(s.opensanctions_api_key, "OPENSANCTIONS_API_KEY")
    os_c = client("opensanctions", OPENSANCTIONS_API, {"Authorization": f"ApiKey {os_key}"})
    pp_c = client("paypal", PAYPAL_SANDBOX_API)
    payments = PayPalPayments(
        pp_c,
        client_id=_secret(s.paypal_client_id, "PAYPAL_CLIENT_ID"),
        client_secret=_secret(s.paypal_client_secret, "PAYPAL_CLIENT_SECRET"),
        webhook_scheme="paypal",
        webhook_id=s.paypal_webhook_id,
    )
    pp_c.set_auth_headers(payments.auth_headers)
    clients = [persona_c, os_c, pp_c]
    kyb: KybProvider = UnconfiguredKyb()
    if s.middesk_api_key is not None and s.middesk_api_key.get_secret_value():
        mid_c = client(
            "middesk",
            MIDDESK_SANDBOX_API,
            {"Authorization": f"Bearer {s.middesk_api_key.get_secret_value()}"},
        )
        clients.append(mid_c)
        kyb = MiddeskKyb(mid_c)
    return Providers(
        "sandbox",
        PersonaKyc(
            persona_c,
            template_id=s.persona_inquiry_template_id,
            hosted_base_url=PERSONA_HOSTED,
            webhook_secret=_secret(s.persona_webhook_secret, "PERSONA_WEBHOOK_SECRET"),
        ),
        OpenSanctionsScreening(os_c),
        kyb,
        payments,
        clients,
    )
