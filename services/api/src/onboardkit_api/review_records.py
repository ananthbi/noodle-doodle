"""Records the reviewer and appeal handlers read and write (schema.sql "M2 review and appeals").

Plain data: the Postgres store (`store_sql`) and the in-memory fake (`testing`) both return these.
Free-text fields (`excerpt`, `note`, statement `body`) are never logged, evented or traced.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

ReviewKind = Literal["review", "appeal"]


@dataclass(frozen=True, slots=True)
class QueueItem:
    id: str
    case_id: str
    kind: ReviewKind
    opened_decision_id: str
    appeal_id: str | None
    industry_id: str
    region_id: str
    country: str
    segment: str
    reason_codes: Sequence[str]
    has_injection_signal: bool
    opened_at: datetime
    due_at: datetime
    assignee_sub: str | None = None
    assigned_at: datetime | None = None
    closed_at: datetime | None = None
    closed_by_decision_id: str | None = None


@dataclass(frozen=True, slots=True)
class QueueFilter:
    """Open items only. Bounds are inclusive; `after` is the keyset of the last row seen."""

    sort: Literal["due_at", "opened_at"] = "due_at"
    limit: int = 20
    after: tuple[datetime, str] | None = None
    kind: ReviewKind | None = None
    industry_id: str | None = None
    region_id: str | None = None
    country: str | None = None
    segment: str | None = None
    #: None = any; "" = unassigned; else an analyst subject.
    assignee: str | None = None
    due_before: datetime | None = None
    due_from: datetime | None = None
    opened_before: datetime | None = None
    opened_from: datetime | None = None


@dataclass(frozen=True, slots=True)
class CheckDetail:
    check: str
    status: str
    provider: str | None
    vendor_mode: str | None
    vendor_ref: str | None
    match_score: float | None
    error_code: str | None
    attempt: int
    started_at: datetime
    completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class SignalRecord:
    id: str
    code: str
    source_kind: str
    source_ref: str | None
    source_url: str | None
    excerpt: str | None
    excerpt_truncated: bool
    content_sha256: str | None
    detector: str
    detected_at: datetime


@dataclass(frozen=True, slots=True)
class FullDecision:
    id: str
    tier: str
    risk_score: int
    reason_codes: Sequence[str]
    condition_codes: Sequence[str]
    monthly_limit_minor: int | None
    currency: str | None
    legal_prohibition: bool
    template_id: str
    bundle_hash: str
    bundle_version: str
    decided_by_kind: str
    decided_by: str
    inputs: Mapping[str, Any]
    inputs_sha256: str
    supersedes_id: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AnalystDecisionRecord:
    id: str
    review_item_id: str
    stage: Literal["final", "proposed", "confirmed", "rejected"]
    outcome: Literal["approve", "decline", "uphold", "overturn"]
    reason_code: str
    analyst_sub: str
    analyst_role: Literal["analyst", "senior_analyst"]
    created_at: datetime
    decision_id: str | None = None
    proposal_id: str | None = None
    note: str | None = field(default=None, repr=False)
    summary_id: str | None = None
    summary_agreement: str | None = None


@dataclass(frozen=True, slots=True)
class AppealRecord:
    id: str
    case_id: str
    appealed_decision_id: str
    sla_business_days: int
    opened_at: datetime
    due_at: datetime


@dataclass(frozen=True, slots=True)
class StatementRecord:
    id: str
    appeal_id: str
    body: str = field(repr=False)
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AuditRecord:
    seq: int
    occurred_at: datetime
    actor_type: str
    actor_id: str
    action: str
    object_type: str
    object_id: str


@dataclass(frozen=True, slots=True)
class SummaryRecord:
    id: str
    review_item_id: str
    generator: str
    model: str | None
    prompt_version: str
    claims: Sequence[Mapping[str, Any]]
    evidence_sha256: str
    created_at: datetime
