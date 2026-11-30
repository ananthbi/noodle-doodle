"""Domain models shared across lanes (ADR-0001).

The policy engine is the only producer of ``Decision``. ``MerchantProfile`` holds facts only:
there is no tier, score, limit or decision field anywhere an LLM could fill in.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class Frozen(BaseModel):
    """Immutable, strict-shape base model."""

    model_config = ConfigDict(frozen=True, extra="forbid")


Code = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.:]{1,79}$")]
CheckName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")]
CountryCode = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
CurrencyCode = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Score = Annotated[float, Field(ge=0.0, le=1.0)]


class Tier(StrEnum):
    T1_AUTO_APPROVE = "T1_AUTO_APPROVE"
    T2_CONDITIONAL = "T2_CONDITIONAL"
    T3_REVIEW = "T3_REVIEW"
    DECLINE = "DECLINE"

    @property
    def restrictiveness(self) -> int:
        """0 = most permissive. Most-restrictive-wins takes the max."""
        return _TIER_RANK[self]


_TIER_RANK: dict[Tier, int] = {
    Tier.T1_AUTO_APPROVE: 0,
    Tier.T2_CONDITIONAL: 1,
    Tier.T3_REVIEW: 2,
    Tier.DECLINE: 3,
}


class Segment(StrEnum):
    SOLE_PROP = "sole_prop"
    SMB = "smb"
    ENTERPRISE = "enterprise"


Channel = Literal["social", "in_person", "website", "invoice", "platform", "api"]

CheckStatus = Literal["pass", "warn", "review", "fail", "needs_document", "error"]
"""Terminal check results. The API adds the in-flight values ``pending`` and ``action_required``."""


class Money(Frozen):
    amount_minor: Annotated[int, Field(ge=0)]
    currency: CurrencyCode


class MerchantProfile(Frozen):
    """Drafted or confirmed business facts. Only the confirmation step sets ``confirmed``."""

    business_name: Annotated[str, Field(max_length=200)] | None = None
    description: Annotated[str, Field(max_length=2000)] | None = None
    industry_id: Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]{1,63}$")] | None = None
    industry_confidence: Score = 0.0
    segment: Segment | None = None
    country: CountryCode | None = None
    channels: tuple[Channel, ...] = ()
    web_url: Annotated[str, Field(max_length=2048)] | None = None
    expected_monthly_volume: Money | None = None
    confirmed: bool = False


CategoryMatch = Literal["match", "no_match", "conflict", "not_evaluated"]
"""Web-presence category match (backlog-m2 task 10; read by decide() only when enabled)."""


class IndustryCode(Frozen):
    """A vendor's industry classification, normalized (e.g. Middesk NAICS on a KYB result).

    Only the scheme and the numeric code are kept: no vendor label text. Matched against the
    industry packs' ``naics`` / ``mcc`` lists for corroboration (ADR-0001, decision 2026-11-30).
    """

    scheme: Literal["naics", "mcc"]
    code: Annotated[str, Field(pattern=r"^[0-9]{2,6}$")]


class CheckResult(Frozen):
    """A terminal check result from a provider. No free text, no vendor payloads, no PII."""

    check: CheckName
    status: CheckStatus
    provider: Code | None = None
    match_score: Score | None = Field(
        default=None,
        description="Sanctions vendor match score (0-1); only meaningful for sanctions.",
    )
    secondary_attribute_match: bool | None = Field(
        default=None,
        description="Sanctions: DOB/country or jurisdiction/registration also matched.",
    )
    reason_code: Code | None = None
    error_code: Code | None = None
    category_match: CategoryMatch | None = Field(
        default=None, description="web_presence only: category match against the pack keywords."
    )
    industry_code: IndustryCode | None = Field(
        default=None,
        description="KYB only: the vendor's industry classification (corroboration input).",
    )


class Signal(Frozen):
    """An escalation-only signal.

    Its weight comes from the pack (``policy.signal_weights``), never from the producer, so a
    model-produced signal cannot lower risk.
    """

    code: Code
    source: Code = "system"


class RiskItem(Frozen):
    code: Code
    points: int


class Condition(Frozen):
    """A structured approval condition; copy comes from ``template_id`` (FR-1.7)."""

    code: Code
    template_id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{1,63}$")]
    reserve_percent: Annotated[float, Field(gt=0, le=100)] | None = None
    reserve_days: Annotated[int, Field(ge=1, le=365)] | None = None
    payout_hold_business_days: Annotated[int, Field(ge=1, le=30)] | None = None


class Decision(Frozen):
    tier: Tier
    risk_score: int
    risk_breakdown: tuple[RiskItem, ...]
    reason_codes: tuple[Code, ...]
    legal_prohibition: bool
    template_id: str
    monthly_limit: Money | None
    conditions: tuple[Condition, ...]
    review_sla_hours: int | None
    appeal_sla_business_days: int | None
    bundle_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    bundle_version: str
    inputs_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    decided_by_kind: Literal["policy_engine"] = "policy_engine"


class LimitsMinor(Frozen):
    tier1_monthly: Annotated[int, Field(ge=0)]
    tier2_monthly: Annotated[int, Field(ge=0)]


class EffectivePolicy(Frozen):
    """The composed policy for one merchant against one pinned bundle."""

    bundle_hash: str
    bundle_version: str
    region_id: str
    country: CountryCode
    country_name: str
    currency: CurrencyCode
    kyb_provider: Literal["middesk", "persona"]
    industry_id: str
    industry_confirmed: bool
    industry_confidence: Score
    segment: Segment
    segment_assumed: bool
    required_checks: tuple[CheckName, ...]
    documents: dict[str, str]
    risk_breakdown: tuple[RiskItem, ...]
    base_risk: int
    prohibited: bool
    restricted: bool
    limits: LimitsMinor
    integration_preferences: tuple[str, ...]


class Unsupported(Frozen):
    """The merchant's country or segment is not supported: waitlist (ADR-0002)."""

    reason: Literal["country_unsupported", "segment_unsupported"]
    country: CountryCode | None
    segment: Segment | None
    template_id: str = "case.waitlisted"
