"""In-process deterministic mocks (no network). For unit tests of other lanes and for
`VENDOR_MODE=mock` without `MOCK_VENDOR_URL`. Compose/E2E use the HTTP adapters against the mock
vendor server instead, so the real adapter code is exercised end to end."""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from onboardkit_policy import CheckResult, IndustryCode
from onboardkit_policy.models import CheckStatus
from onboardkit_providers.errors import NotFinalError
from onboardkit_providers.mock_logic import (
    KycOutcome,
    kyb_naics,
    kyb_status,
    sanctions_hits,
    tin_verification_status,
)
from onboardkit_providers.models import (
    InquiryRef,
    KybRef,
    KybSubject,
    KycWebhookEvent,
    PaymentArtifact,
    PaymentWebhookEvent,
    ScreeningSubject,
)
from onboardkit_providers.paypal import parse_paypal_webhook
from onboardkit_providers.persona import parse_persona_webhook
from onboardkit_providers.results import check_result
from onboardkit_providers.signing import persona_verify, standard_webhooks_verify

_KYC_STATUS: dict[str, CheckStatus] = {
    "approved": "pass",
    "declined": "fail",
    "needs_review": "review",
}
_KYB_STATUS: dict[str, CheckStatus] = {
    "approved": "pass",
    "rejected": "fail",
    "in_review": "review",
}


def _mock_id(prefix: str, *parts: str) -> str:
    return prefix + uuid.uuid5(uuid.NAMESPACE_URL, "|".join(parts)).hex[:20]


class MockKyc:
    name = "persona"

    def __init__(self, webhook_secret: str, hosted_base_url: str = "http://localhost:8900/persona"):
        self._secret = webhook_secret
        self._hosted = hosted_base_url.rstrip("/")
        self._outcomes: dict[str, KycOutcome | None] = {}

    async def create_inquiry(self, case_id: str, tenant_id: str) -> InquiryRef:
        inquiry_id = _mock_id("inq_", tenant_id, case_id)
        self._outcomes.setdefault(inquiry_id, None)
        return InquiryRef(
            id=inquiry_id, hosted_url=f"{self._hosted}/verify?inquiry-id={inquiry_id}"
        )

    def complete(self, inquiry_id: str, outcome: KycOutcome = "approved") -> None:
        """Test hook: the merchant finished the hosted flow."""
        self._outcomes[inquiry_id] = outcome

    def _outcome(self, inquiry_id: str) -> KycOutcome:
        outcome = self._outcomes.get(inquiry_id)
        if outcome is None:
            raise NotFinalError(self.name, "get_inquiry", "pending")
        return outcome

    async def get_inquiry(self, inquiry_id: str) -> CheckResult:
        return check_result("identity", _KYC_STATUS[self._outcome(inquiry_id)], provider="mock")

    async def get_inquiry_checks(self, inquiry_id: str) -> list[CheckResult]:
        outcome = self._outcome(inquiry_id)
        tin: CheckStatus = "pass" if tin_verification_status(outcome) == "passed" else "fail"
        return [
            check_result("identity", _KYC_STATUS[outcome], provider="mock"),
            check_result("tax_id", tin, provider="mock"),
        ]

    async def create_business_inquiry(self, case_id: str, tenant_id: str) -> InquiryRef:
        """Hosted KYB inquiry (CA). Completed with the same `complete()` test hook."""
        inquiry_id = _mock_id("inq_", "kyb", tenant_id, case_id)
        self._outcomes.setdefault(inquiry_id, None)
        return InquiryRef(
            id=inquiry_id, hosted_url=f"{self._hosted}/verify?inquiry-id={inquiry_id}"
        )

    async def get_business_checks(self, inquiry_id: str) -> list[CheckResult]:
        status = _KYC_STATUS[self._outcome(inquiry_id)]
        return [
            check_result(name, status, provider="mock")
            for name in ("business_registration", "business_number", "beneficial_owners")
        ]

    async def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> bool:
        return persona_verify(self._secret, headers, body)

    def parse_webhook(self, body: bytes) -> KycWebhookEvent:
        return parse_persona_webhook(body)


class MockSanctions:
    name = "opensanctions"

    async def screen(self, subject: ScreeningSubject) -> CheckResult:
        hits = sanctions_hits(subject.name)
        if not hits:
            return check_result("sanctions", "pass", provider="mock", match_score=0.0)
        best = max(hits, key=lambda h: h.score)
        return check_result(
            "sanctions",
            "review" if best.match else "pass",
            provider="mock",
            match_score=best.score,
            secondary_attribute_match=best.secondary,
        )


class MockKyb:
    """Stateless, so the vault (which creates the business) and the worker (which reads the
    result) agree across processes: the synthetic outcome and NAICS code ride in the mock id."""

    name = "middesk"

    async def verify(self, subject: KybSubject) -> KybRef:
        naics = kyb_naics(subject.legal_name) or "0"
        status = kyb_status(subject.legal_name)
        business_id = f"{_mock_id('biz_', subject.external_id)}.{status}.{naics}"
        return KybRef(id=business_id, status="pending")

    async def get_result(self, business_id: str) -> CheckResult:
        _, _, rest = business_id.partition(".")
        status, _, naics = rest.partition(".")
        if status not in _KYB_STATUS:
            raise NotFinalError(self.name, "get_business", "unknown")
        code = IndustryCode(scheme="naics", code=naics) if naics not in ("", "0") else None
        return check_result(
            "business_registration", _KYB_STATUS[status], provider="mock", industry_code=code
        )


class MockPayments:
    name = "paypal"

    def __init__(self, webhook_secret: str, base_url: str = "http://localhost:8900/paypal"):
        self._secret = webhook_secret
        self._base = base_url.rstrip("/")

    async def create_test_order(
        self, case_id: str, amount_minor: int, currency: str
    ) -> PaymentArtifact:
        order_id = _mock_id("ORD", case_id).upper()
        return PaymentArtifact(
            order_id=order_id,
            approve_url=f"{self._base}/checkoutnow?token={order_id}",
            amount_minor=amount_minor,
            currency=currency,
        )

    async def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> bool:
        return standard_webhooks_verify(self._secret, headers, body)

    def parse_webhook(self, body: bytes) -> PaymentWebhookEvent:
        return parse_paypal_webhook(body)
