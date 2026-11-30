"""Interfaces the workflow steps depend on. Adapters live in ``onboardkit_worker.adapters``; unit
tests use
in-memory fakes. Keeping steps behind these ports keeps them engine-agnostic (ADR-0005: a later
move to Temporal is mostly re-wrapping).

Every state change goes through ``CaseStore.apply(Mutation)``: one database transaction that
checks the mutation's guards, applies case/check/decision/payment changes, appends case events and
audit entries, and commits. If any guard fails nothing is written and ``apply`` returns ``False``.
That is what
makes each step idempotent: a step re-executed after a crash finds its guard already consumed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from onboardkit_policy.bundle import Bundle

CaseStatus = Literal[
    "intake",
    "awaiting_confirmation",
    "verifying",
    "in_review",
    "awaiting_payment",
    "live",
    "declined",
    "waitlisted",
]


@dataclass(frozen=True, slots=True)
class CaseRow:
    id: str
    tenant_id: str
    merchant_id: str
    status: CaseStatus
    profile: Mapping[str, Any] | None
    profile_revision: int
    profile_confirmed_revision: int | None
    bundle_hash: str | None
    bundle_version: str | None
    required_checks: tuple[str, ...]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CheckRow:
    check: str
    status: str
    provider: str | None = None
    vendor_ref: str | None = None
    action_url: str | None = None
    match_score: float | None = None
    error_code: str | None = None
    attempt: int = 1


@dataclass(frozen=True, slots=True)
class DecisionRow:
    """A ``decisions`` row (policy engine or analyst). ``inputs`` holds no identifying text."""

    id: str
    tier: str
    reason_codes: tuple[str, ...]
    decided_by_kind: str
    bundle_hash: str
    inputs: Mapping[str, Any]
    risk_score: int | None = None


@dataclass(frozen=True, slots=True)
class CaseFactsRow:
    """Categorical facts of the confirmed profile, for the reviewer summary. The store selects
    only these keys: business name, description and URL are never read (``has_web_url`` only)."""

    industry_id: str | None
    industry_confidence: float | None
    segment: str | None
    country: str | None
    channels: tuple[str, ...]
    has_web_url: bool
    bundle_hash: str | None
    required_checks: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SignalRefRow:
    """A ``case_signals`` row without its source URL or (untrusted) excerpt."""

    id: str
    code: str
    source_kind: str
    detector: str


@dataclass(frozen=True, slots=True)
class ReviewItemRow:
    id: str
    kind: Literal["review", "appeal"]
    appeal_id: str | None
    opened_decision_id: str


@dataclass(frozen=True, slots=True)
class AppealRow:
    id: str
    appealed_decision_id: str
    due_at: datetime


@dataclass(frozen=True, slots=True)
class PaymentRow:
    id: str
    provider: str
    order_id: str
    amount_minor: int
    currency: str
    approve_url: str
    sandbox: bool
    status: str


# ------------------------------------------------------------------ mutation parts
@dataclass(frozen=True, slots=True)
class EventSpec:
    """A case event. ``payload`` is ids, codes and numbers only (core rejects free-text keys)."""

    type: str
    payload: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class AuditSpec:
    action: str
    object_type: str
    object_id: str
    details: Mapping[str, Any] = field(default_factory=dict)
    bundle_hash: str | None = None


@dataclass(frozen=True, slots=True)
class CheckUpsert:
    check: str
    status: str
    provider: str | None = None
    vendor_mode: str | None = None
    vendor_ref: str | None = None
    action_url: str | None = None
    match_score: float | None = None
    error_code: str | None = None
    attempt: int = 1
    completed: bool = False


@dataclass(frozen=True, slots=True)
class DecisionInsert:
    id: str
    tier: str
    risk_score: int
    reason_codes: tuple[str, ...]
    condition_codes: tuple[str, ...]
    monthly_limit_minor: int | None
    currency: str | None
    legal_prohibition: bool
    template_id: str
    bundle_hash: str
    bundle_version: str
    inputs: Mapping[str, Any]
    inputs_sha256: str


@dataclass(frozen=True, slots=True)
class PaymentInsert:
    id: str
    provider: str
    order_id: str
    amount_minor: int
    currency: str
    approve_url: str
    sandbox: bool


@dataclass(frozen=True, slots=True)
class PaymentComplete:
    provider: str
    order_id: str


@dataclass(frozen=True, slots=True)
class PolicyBundleInsert:
    """The pinned bundle's canonical JSON (``policy_bundles``; insert-if-absent)."""

    bundle_hash: str
    bundle_version: str
    canonical_json: str


@dataclass(frozen=True, slots=True)
class SignalInsert:
    """A ``case_signals`` row. ``excerpt`` is attacker-controllable website text: it goes to the
    database only (never logs, events, step outputs or telemetry). Inserted only if no signal with
    the same (code, source_kind, source_ref, source_url, detector) exists for the case."""

    id: str
    code: str
    source_kind: Literal["website", "merchant_message", "check", "policy", "system"]
    detector: str
    source_ref: str | None = None
    source_url: str | None = None
    excerpt: str | None = None
    excerpt_truncated: bool = False
    content_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class ReviewItemInsert:
    """A ``review_queue`` row (T3 review or appeal). Filter columns are categorical facts."""

    id: str
    kind: Literal["review", "appeal"]
    opened_decision_id: str
    industry_id: str
    region_id: str
    country: str
    segment: str
    reason_codes: tuple[str, ...]
    has_injection_signal: bool
    opened_at: datetime
    due_at: datetime
    appeal_id: str | None = None


@dataclass(frozen=True, slots=True)
class AppealInsert:
    id: str
    appealed_decision_id: str
    sla_business_days: int
    opened_at: datetime
    due_at: datetime


@dataclass(frozen=True, slots=True)
class SummaryClaim:
    text: str
    citations: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReviewSummaryDraft:
    """Advisory reviewer summary (FR-4.2 P1, ADR-0015). No tier, score, limit or decision."""

    generator: Literal["offline", "anthropic"]
    model: str | None
    prompt_version: str
    claims: tuple[SummaryClaim, ...]
    evidence_sha256: str


@dataclass(frozen=True, slots=True)
class SummaryInsert:
    id: str
    review_item_id: str
    draft: ReviewSummaryDraft


@dataclass(frozen=True, slots=True)
class AgentMessage:
    """An assistant message. ``body`` is template copy only (FR-1.7), never model output."""

    id: str
    template_id: str
    body: str


# ------------------------------------------------------------------ guards
@dataclass(frozen=True, slots=True)
class StatusIn:
    statuses: frozenset[str]


@dataclass(frozen=True, slots=True)
class RevisionIs:
    revision: int


@dataclass(frozen=True, slots=True)
class CheckNotTerminal:
    """The check row is missing or still pending/action_required."""

    check: str


@dataclass(frozen=True, slots=True)
class NoDecisionWithInputs:
    inputs_sha256: str


@dataclass(frozen=True, slots=True)
class NoOpenPayment:
    pass


@dataclass(frozen=True, slots=True)
class NotPinned:
    """The case has no pinned policy bundle yet (`bundle_hash IS NULL`)."""


@dataclass(frozen=True, slots=True)
class NoOpenReviewItem:
    """No open ``review_queue`` item for the case (the DB allows one at a time)."""


@dataclass(frozen=True, slots=True)
class NoAppealOnCase:
    """The case has never been appealed (Balaji 2026-11-30: every decline is appealable once)."""


Guard = (
    StatusIn
    | RevisionIs
    | CheckNotTerminal
    | NoDecisionWithInputs
    | NoOpenPayment
    | NotPinned
    | NoOpenReviewItem
    | NoAppealOnCase
)

#: Columns of ``cases`` a mutation may set. Anything else is a programming error.
CASE_UPDATABLE = frozenset(
    {
        "status",
        "profile",
        "profile_revision",
        "profile_confirmed_revision",
        "profile_confirmed_at",
        "bundle_hash",
        "bundle_version",
        "required_checks",
        "integration",
        "live_at",
        "ttft_seconds",
    }
)


@dataclass(frozen=True, slots=True)
class Mutation:
    tenant_id: str
    case_id: str
    guards: tuple[Guard, ...] = ()
    case_updates: Mapping[str, Any] = field(default_factory=dict)
    checks: tuple[CheckUpsert, ...] = ()
    decision: DecisionInsert | None = None
    payment_insert: PaymentInsert | None = None
    payment_complete: PaymentComplete | None = None
    agent_messages: tuple[AgentMessage, ...] = ()
    events: tuple[EventSpec, ...] = ()
    audit: tuple[AuditSpec, ...] = ()
    # M2 review and appeals.
    bundle_insert: PolicyBundleInsert | None = None
    signals: tuple[SignalInsert, ...] = ()
    appeal: AppealInsert | None = None
    review_item: ReviewItemInsert | None = None
    summary: SummaryInsert | None = None

    def __post_init__(self) -> None:
        bad = set(self.case_updates) - CASE_UPDATABLE
        if bad:
            raise ValueError(f"case columns not updatable by the worker: {sorted(bad)}")


class CaseStore(Protocol):
    async def get_case(self, tenant_id: str, case_id: str) -> CaseRow:
        """Load a case. ``tenant_id`` comes from the workflow input (set by the api from a
        verified token)."""
        ...

    async def merchant_text(self, tenant_id: str, case_id: str) -> str:
        """All merchant messages of the case, oldest first, joined by newlines."""
        ...

    async def get_checks(self, tenant_id: str, case_id: str) -> Mapping[str, CheckRow]: ...

    async def get_open_payment(self, tenant_id: str, case_id: str) -> PaymentRow | None: ...

    async def latest_decision(self, tenant_id: str, case_id: str) -> DecisionRow | None: ...

    async def get_decision(
        self, tenant_id: str, case_id: str, decision_id: str
    ) -> DecisionRow | None: ...

    async def get_open_review_item(self, tenant_id: str, case_id: str) -> ReviewItemRow | None: ...

    async def get_appeal(self, tenant_id: str, case_id: str) -> AppealRow | None: ...

    async def get_policy_bundle(self, tenant_id: str, bundle_hash: str) -> str | None:
        """The pinned bundle's canonical JSON from ``policy_bundles`` (survives pack changes)."""
        ...

    async def signal_codes(self, tenant_id: str, case_id: str) -> frozenset[str]: ...

    # Reviewer summary reads: categorical facts and codes only, never identifying text.
    async def case_facts(self, tenant_id: str, case_id: str) -> CaseFactsRow | None: ...

    async def signal_refs(self, tenant_id: str, case_id: str) -> tuple[SignalRefRow, ...]:
        """Oldest first (``detected_at``, ``id``), like the api's evidence pack."""
        ...

    async def engine_decision(self, tenant_id: str, case_id: str) -> DecisionRow | None:
        """The latest policy-engine decision (``risk_score`` set)."""
        ...

    async def apply(self, mutation: Mutation) -> bool: ...


# ------------------------------------------------------------------ internal services
@dataclass(frozen=True, slots=True)
class FetchResult:
    requested_url: str
    final_url: str | None
    status: int | None
    text: str
    content_sha256: str | None
    truncated: bool
    blocked_reason: str | None


class FetcherPort(Protocol):
    async def fetch(self, url: str) -> FetchResult: ...


class VaultPort(Protocol):
    async def tokenize(
        self, tenant_id: str, subject_id: str, field_name: str, value: str
    ) -> str: ...

    async def forward(
        self,
        tenant_id: str,
        vendor: str,
        operation: str,
        tokens: Mapping[str, str],
        params: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Returns the PII-stripped ``vendor_response``."""
        ...


class BundleSource(Protocol):
    def current(self, tenant_id: str) -> Bundle: ...

    def by_hash(self, tenant_id: str, bundle_hash: str) -> Bundle | None: ...


class Clock(Protocol):
    def now(self) -> datetime: ...


IdPrefix = Literal["msg", "dec", "pay", "rvw", "apl", "sig", "rsm"]


class IdFactory(Protocol):
    def new(self, prefix: IdPrefix) -> str: ...


class ReviewerSummarizer(Protocol):
    """Advisory reviewer summary with citations (FR-4.2 P1, ADR-0015).

    ``onboardkit_worker.adapters.summary.AgentSummarizer`` builds the agent's evidence from the
    store (refs from ``onboardkit_core.evidence_refs``, as in the api's evidence pack), calls
    ``ReviewerSummaryAgent`` and returns a draft whose citations resolve to evidence refs. Called by
    the worker when a review item opens, never on a request path. ``None`` = no summary.
    """

    async def summarize(
        self, tenant_id: str, case_id: str, review_item_id: str
    ) -> ReviewSummaryDraft | None: ...


class NoopSummarizer:
    """Never produces a summary (tests and wiring without an LLM factory)."""

    async def summarize(
        self, tenant_id: str, case_id: str, review_item_id: str
    ) -> ReviewSummaryDraft | None:
        return None


def summarize(signals: Sequence[tuple[str, str]]) -> list[str]:
    """Sorted unique signal codes (event payloads carry codes, not sources)."""
    return sorted({code for code, _ in signals})
