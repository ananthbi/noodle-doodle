"""Request/response models mirroring packages/contracts/openapi.yaml (the contract is the source
of truth).

Request models forbid unknown fields (`additionalProperties: false`), so a client cannot smuggle
`tenant_id` or decision fields into a command.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

Segment = Literal["sole_prop", "smb", "enterprise"]
Channel = Literal["social", "in_person", "website", "invoice", "platform", "api"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Money(_Strict):
    amount_minor: Annotated[int, Field(ge=0)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class CreateSessionRequest(_Strict):
    locale: Annotated[str, Field(pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")] = "en-US"


class PostMessageRequest(_Strict):
    text: Annotated[str, Field(min_length=1, max_length=4000)]


class ProfileEdits(_Strict):
    business_name: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    description: Annotated[str, Field(max_length=2000)] | None = None
    industry_id: Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]{1,63}$")] | None = None
    segment: Segment | None = None
    country: Annotated[str, Field(pattern=r"^[A-Z]{2}$")] | None = None
    channels: Annotated[list[Channel], Field(max_length=6)] | None = None
    web_url: Annotated[HttpUrl, Field(max_length=2048)] | None = None
    expected_monthly_volume: Money | None = None

    def as_profile_patch(self) -> dict[str, Any]:
        """Only the fields the merchant actually sent (omitted fields keep the drafted value)."""
        patch = self.model_dump(mode="json", exclude_unset=True)
        channels = patch.get("channels")
        if channels is not None and len(set(channels)) != len(channels):
            raise ValueError("channels must be unique")
        return patch


class ConfirmProfileRequest(_Strict):
    profile_revision: Annotated[int, Field(ge=1)]
    edits: ProfileEdits | None = None


#: Syntactic check only (no DNS, no special-use-domain rejection): the magic link proves ownership.
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
EMAIL_PATTERN = rf"^[A-Za-z0-9.!#$%&'*+/=?^_`{{|}}~-]{{1,64}}@{_LABEL}(?:\.{_LABEL})+$"


class ClaimRequest(_Strict):
    email: Annotated[str, Field(max_length=254, pattern=EMAIL_PATTERN)]


class CreateTenantRequest(_Strict):
    slug: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{2,62}$")]
    display_name: Annotated[str, Field(min_length=1, max_length=120)]


# ---------------------------------------------------------------- M2 review and appeals
_UUID7 = r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
ReviewItemId = Annotated[str, Field(pattern=rf"^rvw_{_UUID7}$")]
AnalystSubject = Annotated[str, Field(pattern=r"^[A-Za-z0-9|._:-]{1,255}$")]
ReasonCode = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")]
Note = Annotated[str, Field(min_length=1, max_length=2000)]
SummaryAgreement = Literal["agree", "disagree", "not_used"]
ConditionCodes = Annotated[list[ReasonCode], Field(max_length=10)]


class AssignReviewRequest(_Strict):
    review_item_id: ReviewItemId
    assignee: Annotated[str, Field(pattern=r"^(me|[A-Za-z0-9|._:-]{1,255})$")]
    #: Absent = no check; null = expect unassigned (use `model_fields_set`).
    expected_assignee: AnalystSubject | None = None


class UnassignReviewRequest(_Strict):
    review_item_id: ReviewItemId
    expected_assignee: AnalystSubject | None = None


class ApproveReviewDecision(_Strict):
    outcome: Literal["approve"]
    review_item_id: ReviewItemId
    tier: Literal["T2_CONDITIONAL"]
    reason_code: ReasonCode
    monthly_limit: Money | None = None
    additional_condition_codes: ConditionCodes = Field(default_factory=list)
    note: Note | None = None
    summary_agreement: SummaryAgreement | None = None


class DeclineReviewDecision(_Strict):
    outcome: Literal["decline"]
    review_item_id: ReviewItemId
    reason_code: ReasonCode
    note: Note
    summary_agreement: SummaryAgreement | None = None


class ConfirmReviewDecisionRequest(_Strict):
    proposal_id: Annotated[str, Field(pattern=rf"^adc_{_UUID7}$")]
    confirm: bool
    note: Note | None = None


class UpholdAppealDecision(_Strict):
    outcome: Literal["uphold"]
    appeal_id: Annotated[str, Field(pattern=rf"^apl_{_UUID7}$")]
    reason_code: ReasonCode
    note: Note
    summary_agreement: SummaryAgreement | None = None


class OverturnAppealDecision(_Strict):
    outcome: Literal["overturn"]
    appeal_id: Annotated[str, Field(pattern=rf"^apl_{_UUID7}$")]
    reason_code: ReasonCode
    note: Note
    monthly_limit: Money | None = None
    additional_condition_codes: ConditionCodes = Field(default_factory=list)
    summary_agreement: SummaryAgreement | None = None


class SubmitAppealRequest(_Strict):
    statement: Annotated[str, Field(min_length=1, max_length=4000)]


class ReviewQueueQuery(_Strict):
    """`GET /v1/review/cases` query parameters (invalid -> 400 malformed_request)."""

    kind: Literal["review", "appeal"] | None = None
    industry: Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]{1,63}$")] | None = None
    region: Annotated[str, Field(pattern=r"^[a-z]{2}$")] | None = None
    country: Annotated[str, Field(pattern=r"^[A-Z]{2}$")] | None = None
    segment: Segment | None = None
    assignee: Annotated[str, Field(pattern=r"^(me|unassigned|any|[A-Za-z0-9|._:-]{1,255})$")] = (
        "any"
    )
    sla_state: Literal["ok", "due_soon", "breached"] | None = None
    min_age_hours: Annotated[int, Field(ge=0, le=8760)] | None = None
    max_age_hours: Annotated[int, Field(ge=0, le=8760)] | None = None
    sort: Literal["due_at", "opened_at"] = "due_at"
    limit: Annotated[int, Field(ge=1, le=100)] = 20
    cursor: Annotated[str, Field(max_length=512)] | None = None
