"""Inbound vendor webhooks: adapters from onboardkit_providers to what the ingress handler needs.

Order of operations (enforced in routes/webhooks.py): verify signature + timestamp over the raw
body,
THEN parse into a minimal PII-free view, THEN resolve the case, dedupe and signal the workflow.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from onboardkit_core.constants import TOPIC_KYC_UPDATED, TOPIC_PAYMENT_COMPLETED
from onboardkit_providers.factory import Capability
from onboardkit_providers.protocols import KycProvider, PaymentsProvider


class WebhookParseError(ValueError):
    """A verified body did not have the fields we need (vendor schema drift)."""


@dataclass(frozen=True, slots=True)
class WebhookFacts:
    vendor_event_id: str
    event_type: str
    #: Vendor reference used to find the case (PayPal order id, Persona inquiry id).
    vendor_ref: str
    #: Workflow topic to signal, or None when the event needs no action (still recorded).
    topic: str | None
    signal_payload: Mapping[str, Any] = field(default_factory=dict)


class WebhookSource(Protocol):
    #: Provider names that `resolve_vendor_ref` may have recorded for this vendor.
    ref_providers: tuple[str, ...]

    async def verify(self, headers: Mapping[str, str], body: bytes) -> bool: ...
    def extract(self, body: bytes) -> WebhookFacts: ...


class PaymentsWebhookSource:
    def __init__(self, provider: PaymentsProvider, vendor: str, *, mock_refs: bool = False) -> None:
        self._provider = provider
        self._vendor = vendor
        # A reference recorded by the mock provider is only trusted when the mock is in use.
        self.ref_providers: tuple[str, ...] = (vendor, "mock") if mock_refs else (vendor,)

    async def verify(self, headers: Mapping[str, str], body: bytes) -> bool:
        return await self._provider.verify_webhook(headers, body)

    def extract(self, body: bytes) -> WebhookFacts:
        try:
            event = self._provider.parse_webhook(body)
        except Exception as exc:
            raise WebhookParseError from exc
        topic = TOPIC_PAYMENT_COMPLETED if event.completed else None
        return WebhookFacts(
            vendor_event_id=event.vendor_event_id,
            event_type=event.event_type,
            vendor_ref=event.order_id,
            topic=topic,
            signal_payload={
                "provider": self._vendor,
                "order_id": event.order_id,
                "vendor_event_id": event.vendor_event_id,
                "amount_minor": event.amount_minor,
                "currency": event.currency,
            },
        )


class KycWebhookSource:
    def __init__(self, provider: KycProvider, vendor: str, *, mock_refs: bool = False) -> None:
        self._provider = provider
        self._vendor = vendor
        # A reference recorded by the mock provider is only trusted when the mock is in use.
        self.ref_providers: tuple[str, ...] = (vendor, "mock") if mock_refs else (vendor,)

    async def verify(self, headers: Mapping[str, str], body: bytes) -> bool:
        return await self._provider.verify_webhook(headers, body)

    def extract(self, body: bytes) -> WebhookFacts:
        try:
            event = self._provider.parse_webhook(body)
        except Exception as exc:
            raise WebhookParseError from exc
        return WebhookFacts(
            vendor_event_id=event.vendor_event_id,
            event_type=event.event_name,
            vendor_ref=event.inquiry_id,
            topic=TOPIC_KYC_UPDATED,
            signal_payload={
                "provider": self._vendor,
                "inquiry_id": event.inquiry_id,
                "vendor_event_id": event.vendor_event_id,
                "event_name": event.event_name,
                "status": event.status,
            },
        )


API_PROVIDER_NEEDS: frozenset[Capability] = frozenset({"kyc_webhooks", "payments_webhooks"})


def build_webhook_sources() -> dict[str, WebhookSource]:
    """Webhook sources from `onboardkit_providers.factory.build_providers()` (reads its own env).
    The api only verifies and parses webhooks, so only those capabilities (and credentials) are
    built (least privilege, threat model D4)."""
    from onboardkit_providers.factory import build_providers

    providers = build_providers(needs=API_PROVIDER_NEEDS)
    mock_refs = providers.mode == "mock"
    return {
        "paypal": PaymentsWebhookSource(providers.payments, "paypal", mock_refs=mock_refs),
        "persona": KycWebhookSource(providers.kyc, "persona", mock_refs=mock_refs),
        # "middesk": reserved; not called in J1 (openapi.yaml). Unknown vendors get 404.
    }
