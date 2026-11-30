"""Reviewer summary schemas (FR-4.2, ADR-0001, ADR-0015).

``SummaryDraft`` is the only shape a model fills for the reviewer copilot. Each claim lists the
facts it states as ``(ref, attribute, value)`` triples, so the agent can check every claim against
the evidence before serving it (``onboardkit_agents.faithfulness``). ``ReviewerSummary`` is what the
worker stores and the API serves (OpenAPI ``ReviewerSummary`` minus the ``id`` and
``generated_at`` the worker assigns).

Neither schema has a tier, score, limit, recommendation or decision field
(``tests/test_schema_guard.py``). The summary is advisory and never an input to a decision.
"""

from __future__ import annotations

from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from onboardkit_agents.evidence import EvidenceRef

PROMPT_VERSION = "reviewer-summary-v1"

#: Attributes a claim may state about a cited evidence item (see ``EvidenceIndex``).
FactAttribute = Literal[
    "industry_id",
    "industry_confidence",
    "industry_merchant_chosen",
    "segment",
    "country",
    "channels",
    "has_web_url",
    "check",
    "status",
    "provider",
    "match_score",
    "secondary_attribute_match",
    "reason_code",
    "error_code",
    "category_match",
    "code",
    "source_kind",
    "detector",
    "tier",
    "risk_score",
    "reason_codes",
    "auto_approve_max",
    "conditional_max",
    "points",
    "bundle_version",
    "required_checks",
    "review_sla_hours",
]
FACT_ATTRIBUTES: frozenset[str] = frozenset(get_args(FactAttribute))


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ClaimFact(_Strict):
    ref: EvidenceRef = Field(description="The evidence_ref of the item this fact comes from.")
    attribute: FactAttribute = Field(description="Which attribute of that item the fact states.")
    value: Annotated[str, Field(max_length=200)] = Field(
        description="The attribute's value exactly as it appears in the evidence."
    )


class DraftClaim(_Strict):
    text: Annotated[str, Field(min_length=1, max_length=500)] = Field(
        description="One neutral, factual sentence that restates every listed fact's value."
    )
    facts: Annotated[list[ClaimFact], Field(min_length=1, max_length=10)]


class SummaryDraft(_Strict):
    """What a model may return for the reviewer copilot: factual claims with cited facts."""

    claims: Annotated[list[DraftClaim], Field(max_length=30)]


class SummaryClaim(_Strict):
    """Matches OpenAPI ``SummaryClaim``."""

    text: Annotated[str, Field(min_length=1, max_length=500)]
    citations: Annotated[tuple[EvidenceRef, ...], Field(min_length=1, max_length=10)]


class ReviewerSummary(_Strict):
    """Advisory summary for the analyst (OpenAPI ``ReviewerSummary`` without ``id`` and
    ``generated_at``, which the worker assigns when it stores the row)."""

    advisory: Literal[True] = True
    generator: Literal["offline", "anthropic"]
    model: Annotated[str, Field(max_length=100)] | None = None
    prompt_version: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")] = PROMPT_VERSION
    claims: Annotated[tuple[SummaryClaim, ...], Field(max_length=30)]
    dropped_claims: Annotated[int, Field(ge=0)] = 0
    evidence_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
