"""ORM models for the core database. The DDL source of truth is packages/contracts/db/schema.sql
and the
Alembic migration that reproduces it (constraints, RLS, triggers live in the database, not here).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map = {  # noqa: RUF012 - SQLAlchemy convention
        dict[str, Any]: JSONB,
        datetime: DateTime(timezone=True),
    }


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    slug: Mapped[str] = mapped_column(Text, unique=True)
    display_name: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="active")
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()
    suspended_at: Mapped[datetime | None]
    offboarded_at: Mapped[datetime | None]


class Merchant(Base):
    __tablename__ = "merchants"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    email_token: Mapped[str | None] = mapped_column(Text)
    claimed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _now()


class Case(Base):
    __tablename__ = "cases"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "merchant_id"], ["merchants.tenant_id", "merchants.id"]),
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    merchant_id: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="intake")
    locale: Mapped[str] = mapped_column(Text, server_default="en-US")
    profile: Mapped[dict[str, Any] | None]
    profile_revision: Mapped[int] = mapped_column(Integer, server_default="0")
    profile_confirmed_revision: Mapped[int | None] = mapped_column(Integer)
    profile_confirmed_at: Mapped[datetime | None]
    bundle_hash: Mapped[str | None] = mapped_column(Text)
    bundle_version: Mapped[str | None] = mapped_column(Text)
    required_checks: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    integration: Mapped[dict[str, Any] | None]
    workflow_id: Mapped[str | None] = mapped_column(Text, unique=True)
    event_seq: Mapped[int] = mapped_column(BigInteger, server_default="0")
    live_at: Mapped[datetime | None]
    ttft_seconds: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class CaseMessage(Base):
    __tablename__ = "case_messages"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    case_id: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    template_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class CaseEvent(Base):
    __tablename__ = "case_events"
    tenant_id: Mapped[str] = mapped_column(Text)
    case_id: Mapped[str] = mapped_column(Text, primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    id: Mapped[str] = mapped_column(Text, unique=True)
    type: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    occurred_at: Mapped[datetime] = _now()


class CaseCheck(Base):
    __tablename__ = "case_checks"
    tenant_id: Mapped[str] = mapped_column(Text)
    case_id: Mapped[str] = mapped_column(Text, primary_key=True)
    check_name: Mapped[str] = mapped_column(Text, primary_key=True)
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    provider: Mapped[str | None] = mapped_column(Text)
    vendor_mode: Mapped[str | None] = mapped_column(Text)
    vendor_ref: Mapped[str | None] = mapped_column(Text)
    action_url: Mapped[str | None] = mapped_column(Text)
    match_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    error_code: Mapped[str | None] = mapped_column(Text)
    attempt: Mapped[int] = mapped_column(Integer, server_default="1")
    started_at: Mapped[datetime] = _now()
    completed_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = _now()


class Decision(Base):
    __tablename__ = "decisions"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    case_id: Mapped[str] = mapped_column(Text)
    tier: Mapped[str] = mapped_column(Text)
    risk_score: Mapped[int] = mapped_column(Integer)
    reason_codes: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    condition_codes: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    monthly_limit_minor: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str | None] = mapped_column(String(3))
    legal_prohibition: Mapped[bool] = mapped_column(Boolean, server_default="false")
    template_id: Mapped[str] = mapped_column(Text)
    bundle_hash: Mapped[str] = mapped_column(Text)
    bundle_version: Mapped[str] = mapped_column(Text)
    decided_by_kind: Mapped[str] = mapped_column(Text)
    decided_by: Mapped[str] = mapped_column(Text)
    inputs: Mapped[dict[str, Any]] = mapped_column(JSONB)
    inputs_sha256: Mapped[str] = mapped_column(Text)
    supersedes_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class PaymentArtifact(Base):
    __tablename__ = "payment_artifacts"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    case_id: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    order_id: Mapped[str] = mapped_column(Text)
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    approve_url: Mapped[str] = mapped_column(Text)
    sandbox: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(Text, server_default="link_created")
    created_at: Mapped[datetime] = _now()
    completed_at: Mapped[datetime | None]


class WebhookReceipt(Base):
    __tablename__ = "webhook_receipts"
    provider: Mapped[str] = mapped_column(Text, primary_key=True)
    vendor_event_id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    case_id: Mapped[str] = mapped_column(Text)
    event_type: Mapped[str] = mapped_column(Text)
    body_sha256: Mapped[str] = mapped_column(Text)
    received_at: Mapped[datetime] = _now()
    signalled_at: Mapped[datetime | None]


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    tenant_id: Mapped[str] = mapped_column(Text, primary_key=True)
    principal: Mapped[str] = mapped_column(Text, primary_key=True)
    method: Mapped[str] = mapped_column(Text, primary_key=True)
    route: Mapped[str] = mapped_column(Text, primary_key=True)
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    request_sha256: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="in_progress")
    response_status: Mapped[int | None] = mapped_column(Integer)
    response_headers: Mapped[dict[str, Any] | None]
    response_body: Mapped[dict[str, Any] | None]
    created_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AuditLog(Base):
    __tablename__ = "audit_log"
    tenant_id: Mapped[str] = mapped_column(Text, primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    occurred_at: Mapped[datetime]
    actor_type: Mapped[str] = mapped_column(Text)
    actor_id: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    object_type: Mapped[str] = mapped_column(Text)
    object_id: Mapped[str] = mapped_column(Text)
    case_id: Mapped[str | None] = mapped_column(Text)
    bundle_hash: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    prev_hash: Mapped[bytes] = mapped_column(LargeBinary)
    hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)


class AuditChainHead(Base):
    __tablename__ = "audit_chain_heads"
    tenant_id: Mapped[str] = mapped_column(Text, primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger)
    hash: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = _now()


class PlatformAuditLog(Base):
    __tablename__ = "platform_audit_log"
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    occurred_at: Mapped[datetime]
    actor_type: Mapped[str] = mapped_column(Text)
    actor_id: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    object_type: Mapped[str] = mapped_column(Text)
    object_id: Mapped[str] = mapped_column(Text)
    target_tenant_id: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    prev_hash: Mapped[bytes] = mapped_column(LargeBinary)
    hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)


class PlatformAuditChainHead(Base):
    __tablename__ = "platform_audit_chain_head"
    singleton: Mapped[bool] = mapped_column(Boolean, primary_key=True, server_default="true")
    seq: Mapped[int] = mapped_column(BigInteger)
    hash: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = _now()


# ---------------------------------------------------------------- M2 review and appeals
# Migration 0002_review_appeals. Append-only tables are written by INSERT only (DB triggers forbid
# UPDATE/DELETE); review_queue is the one updatable projection.


class PolicyBundle(Base):
    __tablename__ = "policy_bundles"
    tenant_id: Mapped[str] = mapped_column(Text, primary_key=True)
    bundle_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    bundle_version: Mapped[str] = mapped_column(Text)
    canonical_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class CaseSignal(Base):
    __tablename__ = "case_signals"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    case_id: Mapped[str] = mapped_column(Text)
    code: Mapped[str] = mapped_column(Text)
    source_kind: Mapped[str] = mapped_column(Text)
    source_ref: Mapped[str | None] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(Text)
    #: Attacker-controllable text: never logged, never in events or workflow inputs.
    excerpt: Mapped[str | None] = mapped_column(Text)
    excerpt_truncated: Mapped[bool] = mapped_column(Boolean, server_default="false")
    content_sha256: Mapped[str | None] = mapped_column(Text)
    detector: Mapped[str] = mapped_column(Text)
    detected_at: Mapped[datetime] = _now()


class Appeal(Base):
    __tablename__ = "appeals"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    case_id: Mapped[str] = mapped_column(Text)
    appealed_decision_id: Mapped[str] = mapped_column(Text, unique=True)
    sla_business_days: Mapped[int] = mapped_column(Integer)
    opened_at: Mapped[datetime] = _now()
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AppealStatement(Base):
    __tablename__ = "appeal_statements"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    appeal_id: Mapped[str] = mapped_column(Text)
    #: Merchant free text (same handling as case_messages.body).
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class ReviewQueueItem(Base):
    __tablename__ = "review_queue"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    case_id: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    opened_decision_id: Mapped[str] = mapped_column(Text)
    appeal_id: Mapped[str | None] = mapped_column(Text)
    industry_id: Mapped[str] = mapped_column(Text)
    region_id: Mapped[str] = mapped_column(Text)
    country: Mapped[str] = mapped_column(String(2))
    segment: Mapped[str] = mapped_column(Text)
    reason_codes: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    has_injection_signal: Mapped[bool] = mapped_column(Boolean, server_default="false")
    opened_at: Mapped[datetime] = _now()
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    assignee_sub: Mapped[str | None] = mapped_column(Text)
    assigned_at: Mapped[datetime | None]
    closed_at: Mapped[datetime | None]
    closed_by_decision_id: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = _now()


class ReviewAssignment(Base):
    __tablename__ = "review_assignments"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    review_item_id: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    assignee_sub: Mapped[str] = mapped_column(Text)
    actor_sub: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class ReviewSummary(Base):
    __tablename__ = "review_summaries"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    review_item_id: Mapped[str] = mapped_column(Text)
    generator: Mapped[str] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    claims: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    evidence_sha256: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class AnalystDecision(Base):
    __tablename__ = "analyst_decisions"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text)
    review_item_id: Mapped[str] = mapped_column(Text)
    stage: Mapped[str] = mapped_column(Text, server_default="final")
    outcome: Mapped[str] = mapped_column(Text)
    reason_code: Mapped[str] = mapped_column(Text)
    #: Analyst free text: never logged, never in events.
    note: Mapped[str | None] = mapped_column(Text)
    decision_id: Mapped[str | None] = mapped_column(Text)
    proposal_id: Mapped[str | None] = mapped_column(Text)
    analyst_sub: Mapped[str] = mapped_column(Text)
    analyst_role: Mapped[str] = mapped_column(Text)
    summary_id: Mapped[str | None] = mapped_column(Text)
    summary_agreement: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
