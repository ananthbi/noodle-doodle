"""Vendor provider interfaces (docs/plan/backlog-m0-m1.md, "onboardkit_providers").

All calls are async. `verify_webhook` is async because PayPal verification is a postback to PayPal.
Webhook handlers must call `verify_webhook` on the raw bytes before `parse_webhook`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, runtime_checkable

from onboardkit_policy import CheckResult
from onboardkit_providers.models import (
    InquiryRef,
    KybRef,
    KybSubject,
    KycWebhookEvent,
    PaymentArtifact,
    PaymentWebhookEvent,
    ScreeningSubject,
)


@runtime_checkable
class KycProvider(Protocol):
    name: str

    async def create_inquiry(self, case_id: str, tenant_id: str) -> InquiryRef: ...

    async def get_inquiry(self, inquiry_id: str) -> CheckResult:
        """`identity` result. Raises `NotFinalError` while the inquiry is in progress."""
        ...

    async def get_inquiry_checks(self, inquiry_id: str) -> list[CheckResult]:
        """`identity` plus `tax_id` (if the template collects a TIN). Raises `NotFinalError`."""
        ...

    async def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> bool: ...

    def parse_webhook(self, body: bytes) -> KycWebhookEvent: ...


@runtime_checkable
class HostedKybProvider(Protocol):
    """Vendor-hosted business verification (Persona KYB for CA corporations, ADR-0008 D7).

    The merchant completes the business registry lookup, Business Number and beneficial-owner
    capture in the vendor's hosted flow; we keep the inquiry id and statuses only.
    """

    name: str

    async def create_business_inquiry(self, case_id: str, tenant_id: str) -> InquiryRef: ...

    async def get_business_checks(self, inquiry_id: str) -> list[CheckResult]:
        """`business_registration`, `business_number`, `beneficial_owners`. Raises
        `NotFinalError` while the inquiry is in progress."""
        ...


@runtime_checkable
class SanctionsProvider(Protocol):
    name: str

    async def screen(self, subject: ScreeningSubject) -> CheckResult:
        """`sanctions` result with `match_score` (0-1). Never returns matched-entity names."""
        ...


@runtime_checkable
class KybProvider(Protocol):
    name: str

    async def verify(self, subject: KybSubject) -> KybRef: ...

    async def get_result(self, business_id: str) -> CheckResult:
        """`business_registration` result, with the vendor's normalized `industry_code` when it
        reports one. Raises `NotFinalError` while still in review."""
        ...


@runtime_checkable
class PaymentsProvider(Protocol):
    name: str

    async def create_test_order(
        self, case_id: str, amount_minor: int, currency: str
    ) -> PaymentArtifact: ...

    async def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> bool: ...

    def parse_webhook(self, body: bytes) -> PaymentWebhookEvent: ...
