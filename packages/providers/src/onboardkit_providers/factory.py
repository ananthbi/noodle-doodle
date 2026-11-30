"""Select provider implementations from `VENDOR_MODE`.

* `mock` + `MOCK_VENDOR_URL` set (compose, E2E): the real HTTP adapters pointed at the mock vendor
  server, so adapter code runs end to end. Mock webhooks: Persona-Signature / Standard Webhooks with
  `MOCK_WEBHOOK_SECRET`.
* `mock` without `MOCK_VENDOR_URL` (unit tests): in-process deterministic mocks, no network.
* `sandbox`: real vendor sandboxes; missing keys fail at startup (Middesk is optional: without
  a key, KYB calls fail closed with `vendor_unavailable`).

Least privilege (threat model D4): each service passes the capabilities it uses (`needs`), and in
`sandbox` mode only those are built, so each process needs only its own vendor credentials:

* api: `kyc_webhooks`, `payments_webhooks` (verify and parse Persona/PayPal webhooks)
* worker: `kyc`, `kyb`, `payments` (create/read Persona KYC and KYB inquiries, read Middesk
  results (no PII is sent on a read), create PayPal test orders)
* vault: `sanctions`, `kyb` (detokenize-and-forward to OpenSanctions/Middesk)

A capability that was not requested is a stub that raises `ProviderConfigError` when used.
Mock modes need no real credentials and always build everything.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Literal, NoReturn, get_args

import httpx

from onboardkit_policy import CheckResult
from onboardkit_providers.errors import VendorUnavailableError
from onboardkit_providers.http import VendorHttpClient
from onboardkit_providers.middesk import MiddeskKyb
from onboardkit_providers.mocks import MockKyb, MockKyc, MockPayments, MockSanctions
from onboardkit_providers.models import (
    InquiryRef,
    KybRef,
    KybSubject,
    KycWebhookEvent,
    PaymentArtifact,
    PaymentWebhookEvent,
    ScreeningSubject,
)
from onboardkit_providers.opensanctions import OpenSanctionsScreening
from onboardkit_providers.paypal import PayPalPayments
from onboardkit_providers.persona import PersonaKyc, parse_persona_webhook, persona_headers
from onboardkit_providers.protocols import (
    HostedKybProvider,
    KybProvider,
    KycProvider,
    PaymentsProvider,
    SanctionsProvider,
)
from onboardkit_providers.settings import ProviderSettings
from onboardkit_providers.signing import persona_verify
from onboardkit_providers.telemetry import webhook_verifications

Capability = Literal["kyc", "kyc_webhooks", "sanctions", "kyb", "payments", "payments_webhooks"]
ALL_CAPABILITIES: frozenset[Capability] = frozenset(get_args(Capability))

PERSONA_API = "https://api.withpersona.com"
PERSONA_HOSTED = "https://inquiry.withpersona.com"
OPENSANCTIONS_API = "https://api.opensanctions.org"
MIDDESK_SANDBOX_API = "https://api-sandbox.middesk.com"
PAYPAL_SANDBOX_API = "https://api-m.sandbox.paypal.com"
#: The mock vendor server answers inquiries created from this template with KYB verifications.
MOCK_KYB_TEMPLATE_ID = "itmpl_mock_kyb"


class ProviderConfigError(ValueError):
    pass


class UnconfiguredKyb:
    name = "middesk"

    async def verify(self, subject: KybSubject) -> KybRef:
        raise VendorUnavailableError(self.name, "create_business", "MIDDESK_API_KEY not set")

    async def get_result(self, business_id: str) -> CheckResult:
        raise VendorUnavailableError(self.name, "get_business", "MIDDESK_API_KEY not set")


def _not_provisioned(vendor: str, capability: str) -> NoReturn:
    raise ProviderConfigError(
        f"{vendor} {capability} is not provisioned in this service (build_providers needs=...)"
    )


class _UnprovisionedKyc:
    """KYC stub for a service that neither calls Persona nor verifies its webhooks."""

    name = "persona"

    async def create_inquiry(self, case_id: str, tenant_id: str) -> InquiryRef:
        _not_provisioned(self.name, "kyc")

    async def get_inquiry(self, inquiry_id: str) -> CheckResult:
        _not_provisioned(self.name, "kyc")

    async def get_inquiry_checks(self, inquiry_id: str) -> list[CheckResult]:
        _not_provisioned(self.name, "kyc")

    async def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> bool:
        _not_provisioned(self.name, "kyc_webhooks")

    def parse_webhook(self, body: bytes) -> KycWebhookEvent:
        _not_provisioned(self.name, "kyc_webhooks")


class PersonaWebhookOnlyKyc(_UnprovisionedKyc):
    """Persona webhook verification without the Persona API key (the api's only KYC need)."""

    def __init__(self, webhook_secret: str) -> None:
        self._webhook_secret = webhook_secret

    async def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> bool:
        ok = persona_verify(self._webhook_secret, headers, body)
        webhook_verifications.add(1, {"vendor": self.name, "valid": ok})
        return ok

    def parse_webhook(self, body: bytes) -> KycWebhookEvent:
        return parse_persona_webhook(body)


class _UnprovisionedHostedKyb:
    name = "persona"

    async def create_business_inquiry(self, case_id: str, tenant_id: str) -> InquiryRef:
        _not_provisioned(self.name, "kyc")

    async def get_business_checks(self, inquiry_id: str) -> list[CheckResult]:
        _not_provisioned(self.name, "kyc")


class _UnprovisionedSanctions:
    name = "opensanctions"

    async def screen(self, subject: ScreeningSubject) -> CheckResult:
        _not_provisioned(self.name, "sanctions")


class _UnprovisionedKyb:
    name = "middesk"

    async def verify(self, subject: KybSubject) -> KybRef:
        _not_provisioned(self.name, "kyb")

    async def get_result(self, business_id: str) -> CheckResult:
        _not_provisioned(self.name, "kyb")


class _UnprovisionedPayments:
    name = "paypal"

    async def create_test_order(
        self, case_id: str, amount_minor: int, currency: str
    ) -> PaymentArtifact:
        _not_provisioned(self.name, "payments")

    async def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> bool:
        _not_provisioned(self.name, "payments_webhooks")

    def parse_webhook(self, body: bytes) -> PaymentWebhookEvent:
        _not_provisioned(self.name, "payments_webhooks")


@dataclass
class Providers:
    mode: str
    kyc: KycProvider
    sanctions: SanctionsProvider
    kyb: KybProvider
    payments: PaymentsProvider
    _clients: list[VendorHttpClient] = field(default_factory=list)
    #: Hosted business verification (Persona KYB, CA). Shares the Persona `kyc` credentials.
    kyb_hosted: HostedKybProvider = field(default_factory=_UnprovisionedHostedKyb)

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
    needs: Collection[Capability] = ALL_CAPABILITIES,
) -> Providers:
    """Build providers. In `sandbox` mode only the capabilities in `needs` are built, and only
    their credentials are required (least privilege, threat model D4)."""
    s = settings or ProviderSettings()
    unknown = set(needs) - ALL_CAPABILITIES
    if unknown:
        raise ProviderConfigError(f"unknown provider capabilities: {sorted(unknown)}")
    timeout = httpx.Timeout(s.vendor_timeout_s, connect=min(2.0, s.vendor_timeout_s))

    def client(vendor: str, base: str, headers: dict[str, str] | None = None) -> VendorHttpClient:
        return VendorHttpClient(vendor, base, headers=headers, timeout=timeout, transport=transport)

    if s.vendor_mode == "mock" and not s.mock_vendor_url:
        secret = s.mock_secret()
        kyc = MockKyc(secret)
        return Providers(
            "mock", kyc, MockSanctions(), MockKyb(), MockPayments(secret), kyb_hosted=kyc
        )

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
        persona = PersonaKyc(
            persona_c,
            template_id="itmpl_mock",
            hosted_base_url=f"{public}/persona",
            webhook_secret=secret,
            kyb_template_id=MOCK_KYB_TEMPLATE_ID,
        )
        return Providers(
            "mock",
            persona,
            OpenSanctionsScreening(os_c),
            MiddeskKyb(mid_c),
            payments,
            [persona_c, os_c, mid_c, pp_c],
            kyb_hosted=persona,
        )

    return _build_sandbox(s, frozenset(needs), client)


def _build_sandbox(
    s: ProviderSettings,
    needs: frozenset[Capability],
    client: Callable[[str, str, dict[str, str] | None], VendorHttpClient],
) -> Providers:
    clients: list[VendorHttpClient] = []

    kyc: KycProvider = _UnprovisionedKyc()
    kyb_hosted: HostedKybProvider = _UnprovisionedHostedKyb()
    persona_key = template_id = hook_secret = ""
    if "kyc" in needs:
        persona_key = _secret(s.persona_api_key, "PERSONA_API_KEY")
        template_id = s.persona_inquiry_template_id
        if not template_id:
            raise ProviderConfigError(
                "PERSONA_INQUIRY_TEMPLATE_ID is required for VENDOR_MODE=sandbox"
            )
    if "kyc_webhooks" in needs:
        hook_secret = _secret(s.persona_webhook_secret, "PERSONA_WEBHOOK_SECRET")
        kyc = PersonaWebhookOnlyKyc(hook_secret)
    if persona_key:
        persona_c = client(
            "persona", PERSONA_API, {**persona_headers(), "Authorization": f"Bearer {persona_key}"}
        )
        clients.append(persona_c)
        # Without `kyc_webhooks` the secret is empty and verify_webhook always returns False.
        # Without PERSONA_KYB_TEMPLATE_ID, hosted KYB fails closed (vendor_unavailable -> T3).
        persona = PersonaKyc(
            persona_c,
            template_id=template_id,
            hosted_base_url=PERSONA_HOSTED,
            webhook_secret=hook_secret,
            kyb_template_id=s.persona_kyb_template_id,
        )
        kyc = kyb_hosted = persona

    sanctions: SanctionsProvider = _UnprovisionedSanctions()
    if "sanctions" in needs:
        os_key = _secret(s.opensanctions_api_key, "OPENSANCTIONS_API_KEY")
        os_c = client("opensanctions", OPENSANCTIONS_API, {"Authorization": f"ApiKey {os_key}"})
        clients.append(os_c)
        sanctions = OpenSanctionsScreening(os_c)

    kyb: KybProvider = _UnprovisionedKyb()
    if "kyb" in needs:
        kyb = UnconfiguredKyb()
        if s.middesk_api_key is not None and s.middesk_api_key.get_secret_value():
            mid_c = client(
                "middesk",
                MIDDESK_SANDBOX_API,
                {"Authorization": f"Bearer {s.middesk_api_key.get_secret_value()}"},
            )
            clients.append(mid_c)
            kyb = MiddeskKyb(mid_c)

    payments: PaymentsProvider = _UnprovisionedPayments()
    if needs & {"payments", "payments_webhooks"}:
        # PayPal webhook verification is an OAuth-authenticated postback, so both need the
        # client credentials; only webhook verification needs the webhook id.
        webhook_id = ""
        if "payments_webhooks" in needs:
            if not s.paypal_webhook_id:
                raise ProviderConfigError("PAYPAL_WEBHOOK_ID is required for VENDOR_MODE=sandbox")
            webhook_id = s.paypal_webhook_id
        pp_c = client("paypal", PAYPAL_SANDBOX_API, None)
        clients.append(pp_c)
        paypal = PayPalPayments(
            pp_c,
            client_id=_secret(s.paypal_client_id, "PAYPAL_CLIENT_ID"),
            client_secret=_secret(s.paypal_client_secret, "PAYPAL_CLIENT_SECRET"),
            webhook_scheme="paypal",
            webhook_id=webhook_id,
        )
        pp_c.set_auth_headers(paypal.auth_headers)
        payments = paypal

    return Providers("sandbox", kyc, sanctions, kyb, payments, clients, kyb_hosted=kyb_hosted)
