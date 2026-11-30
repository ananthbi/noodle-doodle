"""Typed outputs of the agents (ADR-0001: the model proposes, the policy decides).

Nothing in this module has a decision, tier, score, limit or approval field.
``tests/test_schema_guard.py``
walks the JSON Schema of every model an LLM can fill and fails if one appears. Adding such a field
is a trust-model change and needs an ADR, not a code review.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from onboardkit_agents.evidence import ReviewEvidence
from onboardkit_policy.models import Channel, MerchantProfile, Money, Segment

UNKNOWN_INDUSTRY = "_unknown"

IndustryId = Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]{1,63}$")]
CountryCode = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProfileExtraction(_Strict):
    """What a model is allowed to return for intake: business facts only.

    This is the JSON Schema sent to the LLM as the tool ``input_schema`` and used to validate the
    result. ``extra="forbid"`` means a model that tries to add ``tier`` or ``approved`` fails
    validation and the deterministic fallback is used instead.
    """

    business_name: Annotated[str, Field(max_length=200)] | None = Field(
        default=None, description="Trading name as the merchant states it. Null if not stated."
    )
    description: Annotated[str, Field(max_length=500)] | None = Field(
        default=None, description="One or two neutral sentences describing what the business sells."
    )
    industry_id: IndustryId = Field(description="One of the allowed industry ids, or _unknown.")
    industry_confidence: Annotated[float, Field(ge=0.0, le=1.0)] = Field(
        description="How sure you are about industry_id, 0 to 1."
    )
    segment: Segment | None = Field(
        default=None, description="sole_prop, smb or enterprise; null if unclear."
    )
    country: CountryCode | None = Field(
        default=None,
        description="ISO 3166-1 alpha-2 country where the business operates; null if unclear.",
    )
    channels: list[Channel] = Field(default_factory=list, description="Where the merchant sells.")
    web_url: Annotated[str, Field(max_length=2048)] | None = Field(
        default=None, description="The merchant's own website or social profile URL, if given."
    )
    expected_monthly_volume_minor: Annotated[int, Field(ge=0)] | None = Field(
        default=None,
        description="Expected monthly sales in minor units (cents), if the merchant said.",
    )


class ProfileDraft(_Strict):
    """The intake agent's draft, shown back to the merchant for confirmation (FR-1.3).

    Unconfirmed: none of these facts may move risk until the merchant confirms them (ADR-0001).
    """

    business_name: Annotated[str, Field(max_length=200)] | None = None
    description: Annotated[str, Field(max_length=2000)] | None = None
    industry_id: IndustryId = UNKNOWN_INDUSTRY
    industry_confidence: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    segment: Segment | None = None
    country: CountryCode | None = None
    channels: tuple[Channel, ...] = ()
    web_url: Annotated[str, Field(max_length=2048)] | None = None
    expected_monthly_volume: Money | None = None

    def to_merchant_profile(self, *, confirmed: bool = False) -> MerchantProfile:
        return MerchantProfile(
            business_name=self.business_name,
            description=self.description,
            industry_id=self.industry_id,
            industry_confidence=self.industry_confidence,
            segment=self.segment,
            country=self.country,
            channels=self.channels,
            web_url=self.web_url,
            expected_monthly_volume=self.expected_monthly_volume,
            confirmed=confirmed,
        )


class FencedContent(_Strict):
    """Untrusted third-party content (website, social page, document text), escaped and size-capped.

    ``text`` is already HTML-escaped, so it cannot close the fence it is rendered in.
    """

    source: Annotated[str, Field(max_length=300)]
    text: str
    truncated: bool
    original_chars: Annotated[int, Field(ge=0)]
    content_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    #: Injection heuristics run on the whole raw page at fence time, before capping and escaping,
    #: as ``(pattern_id, escaped excerpt)``. Never rendered to a model.
    injection_findings: tuple[tuple[str, str], ...] = ()

    def render(self) -> str:
        return f'<untrusted_content source="{self.source}">\n{self.text}\n</untrusted_content>'


# ------------------------------------------------------------------ LLM message blocks
class InstructionBlock(_Strict):
    kind: Literal["instruction"] = "instruction"
    text: str


class MerchantTextBlock(_Strict):
    """The merchant's own chat text, already PII-redacted and size-capped (still untrusted)."""

    kind: Literal["merchant_text"] = "merchant_text"
    text: str


class UntrustedBlock(_Strict):
    kind: Literal["untrusted"] = "untrusted"
    content: FencedContent


class EvidenceBlock(_Strict):
    """Reviewer evidence: categorical facts and codes only (no free text, no PII), so it is
    trusted structured data rather than untrusted content."""

    kind: Literal["evidence"] = "evidence"
    evidence: ReviewEvidence


ContentBlock = Annotated[
    InstructionBlock | MerchantTextBlock | UntrustedBlock | EvidenceBlock,
    Field(discriminator="kind"),
]


class LLMMessage(_Strict):
    role: Literal["user", "assistant"] = "user"
    content: tuple[ContentBlock, ...]


# ------------------------------------------------------------------ integrations
class IntegrationOption(_Strict):
    id: str
    name: str
    effort: str
    time_to_live: str
    description: str


class IntegrationRecommendation(_Strict):
    """Matches ``IntegrationRecommendation`` in the OpenAPI contract."""

    primary: IntegrationOption
    alternatives: tuple[IntegrationOption, ...] = Field(default=(), max_length=5)
