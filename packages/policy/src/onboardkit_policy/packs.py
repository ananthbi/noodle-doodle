"""Typed pack models mirroring ``packages/contracts/packs/*.schema.json`` (authoritative)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

from .models import (
    Channel,
    CheckName,
    Code,
    Condition,
    CountryCode,
    CurrencyCode,
    Frozen,
    LimitsMinor,
    Score,
    Segment,
)

RiskPoints = Annotated[int, Field(ge=0, le=1000)]
PackId = Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]{1,63}$")]
TemplateId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{1,63}$")]
SchemaVersion = Literal[1]

UNKNOWN_INDUSTRY = "_unknown"
TEMPLATE_VARIABLES = frozenset(
    {
        "monthly_limit",
        "currency",
        "review_sla_hours",
        "appeal_sla_business_days",
        "reserve_percent",
        "reserve_days",
        "payout_hold_business_days",
        "country_name",
    }
)
REQUIRED_TEMPLATES: dict[str, str] = {
    "decision.t1_approved": "approved",
    "decision.t2_conditional": "approved_with_conditions",
    "decision.t3_review": "in_review",
    "decision.declined_legal": "declined",
    "case.waitlisted": "waitlisted",
    # M2 human review and appeals.
    "decision.declined_after_review": "declined",
    "appeal.received": "appeal",
    "appeal.upheld": "appeal",
    "appeal.overturned": "appeal",
}


class CountryBlock(Frozen):
    name: str
    currency: CurrencyCode
    risk: RiskPoints = 0
    keywords: tuple[str, ...] = ()
    limits_minor: LimitsMinor
    documents: dict[CheckName, str]
    kyb_provider: Literal["middesk", "persona"]
    extra_checks: tuple[CheckName, ...] = ()
    segment_checks: dict[Segment, tuple[CheckName, ...]] = Field(default_factory=dict)
    prohibited_industries: tuple[PackId, ...] = ()
    restricted_industries: tuple[PackId, ...] = ()


class RegionPack(Frozen):
    schema_version: SchemaVersion = 1
    id: Annotated[str, Field(pattern=r"^[a-z]{2}$")]
    name: str
    risk: RiskPoints
    base_checks: tuple[CheckName, ...] = Field(min_length=1)
    segment_checks: dict[Segment, tuple[CheckName, ...]]
    prohibited_industries: tuple[PackId, ...]
    restricted_industries: tuple[PackId, ...]
    countries: dict[CountryCode, CountryBlock] = Field(min_length=1)


class IndustryPack(Frozen):
    schema_version: SchemaVersion = 1
    id: PackId
    name: str
    mcc: tuple[str, ...]
    keywords: tuple[str, ...]
    base_risk: RiskPoints
    prohibited: bool = False
    requires_review: bool = False
    extra_checks: tuple[CheckName, ...] = ()
    integration_preferences: tuple[str, ...] = ()
    #: NAICS code prefixes (2-6 digits) matched against a KYB vendor's industry classification
    #: (corroboration, ADR-0001). None (not an empty tuple) keeps the bundle hash of packs
    #: without the field unchanged.
    naics: tuple[Annotated[str, Field(pattern=r"^[0-9]{2,6}$")], ...] | None = None


class SegmentPack(Frozen):
    schema_version: SchemaVersion = 1
    id: Segment
    name: str
    risk: RiskPoints
    keywords: tuple[str, ...]
    limit_multiplier: Annotated[float, Field(gt=0, le=100)]


class Integration(Frozen):
    id: str
    name: str
    channels: tuple[Channel, ...]
    segments: tuple[Segment, ...]
    effort: str
    time_to_live: str
    description: str


class Thresholds(Frozen):
    auto_approve_max: RiskPoints
    conditional_max: RiskPoints


class SanctionsPolicy(Frozen):
    review_min_score: Score
    auto_decline_min_score: Score
    require_secondary_attribute_match: Literal[True]


class DecisionTemplate(Frozen):
    outcome: Literal[
        "approved",
        "approved_with_conditions",
        "in_review",
        "declined",
        "waitlisted",
        "condition",
        "appeal",
    ]
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    variables: tuple[str, ...] = ()


class WebCategoryMatch(Frozen):
    """Planned second corroboration form (ADR-0001 change log); not read by decide() yet."""

    enabled: bool = False
    min_distinct_keyword_hits: Annotated[int, Field(ge=1, le=20)]
    conflicting_industries: dict[PackId, tuple[PackId, ...]]


class WebPolicyScan(Frozen):
    terms: tuple[str, ...] = Field(min_length=1)
    min_term_hits: Annotated[int, Field(ge=1, le=10)]
    candidate_paths: tuple[str, ...] = Field(max_length=5)
    when_found: Literal["pass"]
    when_missing: Literal["warn", "needs_document", "review"]
    when_unreachable: Literal["error", "needs_document"]


class CheckType(Frozen):
    """Pack parameters for a code executor (e.g. refund_policy, J4)."""

    executor: Literal["web_policy_scan"]
    provider: Literal["fetcher"]
    web_policy_scan: WebPolicyScan | None = None


class ReviewReasonCodes(Frozen):
    approve: tuple[Code, ...] = Field(min_length=1)
    decline: tuple[Code, ...] = Field(min_length=1)
    appeal_uphold: tuple[Code, ...] = Field(min_length=1)
    appeal_overturn: tuple[Code, ...] = Field(min_length=1)


class ReviewPolicy(Frozen):
    """Human review and appeal settings (M2)."""

    reason_codes: ReviewReasonCodes
    four_eyes_decline_segments: tuple[Segment, ...] = ()
    max_appeal_statements: Annotated[int, Field(ge=1, le=20)]


class GlobalPolicy(Frozen):
    schema_version: SchemaVersion = 1
    version: Annotated[str, Field(pattern=r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")]
    thresholds: Thresholds
    signal_weights: dict[Code, RiskPoints]
    force_review_signals: tuple[Code, ...]
    industry_low_confidence_below: Score
    #: Industries adjacent to restricted ones: an AI-proposed, merchant-confirmed-unedited
    #: classification into one of these needs corroboration before any approval (threat T-L3).
    corroboration_required_industries: tuple[PackId, ...] = ()
    web_category_match: WebCategoryMatch | None = None
    check_types: dict[CheckName, CheckType] = Field(default_factory=dict)
    review: ReviewPolicy | None = None
    sanctions: SanctionsPolicy
    tier2_conditions: tuple[Condition, ...]
    post_review_conditions: tuple[Condition, ...]
    review_sla_hours: Annotated[int, Field(ge=1, le=720)]
    appeal_sla_business_days: Annotated[int, Field(ge=1, le=60)] = 5
    decision_templates: dict[TemplateId, DecisionTemplate]
    simulation: dict[str, Any] | None = None


class BundleDocument(Frozen):
    """The composed policy content that is hashed and pinned; the shape overlays patch."""

    policy: GlobalPolicy
    regions: dict[str, RegionPack]
    industries: dict[str, IndustryPack]
    segments: dict[str, SegmentPack]
    integrations: tuple[Integration, ...]
