"""Provider-facing value objects.

`CheckResult` lives in `onboardkit_policy` (see `results.py`). Models that can hold personal data
(`ScreeningSubject`, `KybSubject`) hide those fields from `repr()` so an accidental log line or
traceback never prints them; they are built only inside the vault's forward handler.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

VendorName = Literal["persona", "opensanctions", "middesk", "paypal"]
EntityType = Literal["person", "company"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class InquiryRef(_Frozen):
    """A hosted KYC inquiry. The merchant opens `hosted_url` (`check.action_required`)."""

    id: str
    hosted_url: str


class ScreeningSubject(_Frozen):
    """Sanctions screening input. Name/birth date are PII: vault-internal only, hidden from repr."""

    entity_type: EntityType
    name: str = Field(min_length=1, max_length=300, repr=False)
    birth_date: str | None = Field(default=None, pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$", repr=False)
    country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")


class KybSubject(_Frozen):
    """US business verification input (Middesk). Legal name/TIN are hidden from repr."""

    external_id: str = Field(description="case_id; lets Middesk webhooks map back to the case")
    legal_name: str = Field(min_length=1, max_length=300, repr=False)
    tin: str | None = Field(default=None, pattern=r"^\d{9}$", repr=False)
    address_line1: str | None = Field(default=None, repr=False)
    city: str | None = Field(default=None, repr=False)
    state: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    postal_code: str | None = Field(default=None, repr=False)


class KybRef(_Frozen):
    id: str
    status: str


class PaymentArtifact(_Frozen):
    """A sandbox test order and the buyer approval link."""

    order_id: str
    approve_url: str
    amount_minor: int = Field(ge=1)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    provider: Literal["paypal"] = "paypal"


class PaymentWebhookEvent(_Frozen):
    """Minimal, PII-free view of a verified payment webhook (what the api signals on)."""

    vendor_event_id: str
    event_type: str
    order_id: str
    completed: bool
    amount_minor: int | None = None
    currency: str | None = None


class KycWebhookEvent(_Frozen):
    """Minimal, PII-free view of a verified KYC webhook."""

    vendor_event_id: str
    event_name: str
    inquiry_id: str
    status: str | None = None
