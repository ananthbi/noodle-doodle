"""Persistence ports used by the handlers. `store_sql.SqlStore` implements them on Postgres (RLS);
unit tests use an in-memory fake with the same transactional semantics.

Three scopes, mirroring the database roles:
* `tenant(tid)`   - a transaction with `app.tenant_id` bound (runtime role, RLS enforced)
* `unscoped()`    - no tenant context: only SECURITY DEFINER lookups (`resolve_vendor_ref`)
* `platform()`    - the platform-admin connection (tenant registry + platform audit chain)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from onboardkit_api.review_records import (
    AnalystDecisionRecord,
    AppealRecord,
    AuditRecord,
    CheckDetail,
    FullDecision,
    QueueFilter,
    QueueItem,
    SignalRecord,
    StatementRecord,
    SummaryRecord,
)
from onboardkit_core.audit import ActorType
from onboardkit_core.case_events import CaseEventRecord


@dataclass(frozen=True, slots=True)
class IdemScope:
    tenant_id: str
    principal: str
    method: str
    route: str
    key: str


@dataclass(frozen=True, slots=True)
class IdemRecord:
    request_sha256: str
    status: Literal["in_progress", "completed"]
    response_status: int | None
    response_headers: Mapping[str, str] | None
    response_body: Mapping[str, Any] | None
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class CaseRecord:
    id: str
    tenant_id: str
    merchant_id: str
    status: str
    locale: str
    profile: Mapping[str, Any] | None
    profile_revision: int
    profile_confirmed_at: datetime | None
    bundle_version: str | None
    required_checks: Sequence[str]
    integration: Mapping[str, Any] | None
    event_seq: int
    live_at: datetime | None
    ttft_seconds: float | None
    created_at: datetime
    updated_at: datetime
    claimed: bool
    bundle_hash: str | None = None
    profile_confirmed_revision: int | None = None


@dataclass(frozen=True, slots=True)
class CheckRecord:
    check: str
    status: str
    action_url: str | None
    completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    id: str
    tier: str
    template_id: str
    monthly_limit_minor: int | None
    currency: str | None
    condition_codes: Sequence[str]
    bundle_version: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class PaymentRecord:
    status: str
    approve_url: str | None
    amount_minor: int
    currency: str
    sandbox: bool
    completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class MessageRecord:
    id: str
    role: str
    body: str
    template_id: str | None


@dataclass(frozen=True, slots=True)
class WebhookReceiptRecord:
    provider: str
    vendor_event_id: str
    case_id: str
    signalled: bool


@dataclass(frozen=True, slots=True)
class TenantRecord:
    id: str
    slug: str
    display_name: str
    status: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AuditInput:
    actor_type: ActorType
    actor_id: str
    action: str
    object_type: str
    object_id: str
    case_id: str | None = None
    bundle_hash: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)


class SlugTakenError(Exception):
    pass


class TenantUow(Protocol):
    tenant_id: str

    # idempotency
    async def idem_insert(self, scope: IdemScope, request_sha256: str) -> bool:
        """Insert an in_progress row; False if a live row already exists for the scope."""
        ...

    async def idem_get(self, scope: IdemScope) -> IdemRecord | None: ...
    async def idem_complete(
        self, scope: IdemScope, status: int, headers: Mapping[str, str], body: Mapping[str, Any]
    ) -> None: ...
    async def idem_claim_once(self, scope: IdemScope, marker: str) -> bool:
        """Atomically set the private flag `marker` (a `_`-prefixed key) on a completed row's
        stored body. True only for the first caller; False if already set or no completed row.
        Used so a one-time artefact (the session bearer token) is released at most once per key."""
        ...

    # merchants / cases
    async def create_merchant(self, merchant_id: str) -> None: ...
    async def create_case(
        self, case_id: str, merchant_id: str, locale: str, workflow_id: str
    ) -> None: ...
    async def get_case(self, case_id: str, *, for_update: bool = False) -> CaseRecord | None: ...
    async def update_case_profile(
        self, case_id: str, profile: Mapping[str, Any], revision: int, status: str
    ) -> None: ...
    async def set_case_status(self, case_id: str, status: str) -> None: ...
    async def set_merchant_claim(
        self, merchant_id: str, email_token: str, *, claimed: bool
    ) -> None: ...

    # views
    async def list_checks(self, case_id: str) -> Sequence[CheckRecord]: ...
    async def latest_decision(self, case_id: str) -> DecisionRecord | None: ...
    async def decision_by_id(self, decision_id: str) -> DecisionRecord | None: ...
    async def latest_payment(self, case_id: str) -> PaymentRecord | None: ...

    # messages and events
    async def insert_message(self, message_id: str, case_id: str, role: str, body: str) -> None: ...
    async def messages_by_ids(
        self, case_id: str, ids: Sequence[str]
    ) -> Mapping[str, MessageRecord]: ...
    async def latest_agent_message(
        self, case_id: str, template_id: str
    ) -> MessageRecord | None: ...
    async def append_event(
        self, case_id: str, type_: str, payload: Mapping[str, Any]
    ) -> CaseEventRecord: ...
    async def events_after(
        self, case_id: str, after_seq: int, limit: int
    ) -> Sequence[CaseEventRecord]: ...

    # audit + webhooks
    async def audit(self, entry: AuditInput) -> None: ...
    async def insert_webhook_receipt(
        self,
        provider: str,
        vendor_event_id: str,
        case_id: str,
        event_type: str,
        body_sha256: str,
    ) -> bool:
        """False if (provider, vendor_event_id) was already recorded."""
        ...

    async def get_webhook_receipt(
        self, provider: str, vendor_event_id: str
    ) -> WebhookReceiptRecord | None: ...
    async def mark_webhook_signalled(self, provider: str, vendor_event_id: str) -> None: ...

    # ---- M2 review and appeals (review_records.py)
    async def list_queue(self, f: QueueFilter) -> Sequence[QueueItem]: ...
    async def queue_items_for_case(
        self, case_id: str, *, for_update: bool = False
    ) -> Sequence[QueueItem]:
        """Every work item of the case, oldest first (at most one is open)."""
        ...

    async def set_assignee(self, item_id: str, assignee_sub: str | None, at: datetime) -> None: ...
    async def close_item(self, item_id: str, decision_id: str, at: datetime) -> None: ...
    async def insert_assignment(
        self, assignment_id: str, item_id: str, action: str, assignee_sub: str, actor_sub: str
    ) -> None: ...
    async def check_details(self, case_id: str) -> Sequence[CheckDetail]: ...
    async def case_signals(self, case_id: str) -> Sequence[SignalRecord]: ...
    async def decisions_for_case(self, case_id: str) -> Sequence[FullDecision]:
        """Oldest first."""
        ...

    async def insert_decision(self, case_id: str, d: FullDecision) -> None: ...
    async def analyst_decisions(self, item_ids: Sequence[str]) -> Sequence[AnalystDecisionRecord]:
        """Oldest first."""
        ...

    async def insert_analyst_decision(self, a: AnalystDecisionRecord) -> None: ...
    async def appeal_for_case(self, case_id: str) -> AppealRecord | None: ...
    async def appeal_statements(self, appeal_id: str) -> Sequence[StatementRecord]: ...
    async def insert_appeal_statement(
        self, statement_id: str, appeal_id: str, body: str
    ) -> None: ...
    async def audit_for_case(self, case_id: str, limit: int) -> tuple[Sequence[AuditRecord], int]:
        """The newest ``limit`` entries (oldest first) and the total count."""
        ...

    async def latest_summary(self, item_id: str) -> SummaryRecord | None: ...
    async def policy_bundle(self, bundle_hash: str) -> str | None:
        """The pinned bundle's canonical JSON (``policy_bundles``)."""
        ...

    async def insert_agent_message(
        self, message_id: str, case_id: str, template_id: str, body: str
    ) -> None:
        """Template copy for the merchant (FR-1.7), rendered from the pinned bundle."""
        ...


class UnscopedUow(Protocol):
    async def resolve_vendor_ref(self, provider: str, ref: str) -> tuple[str, str] | None:
        """(tenant_id, case_id) for a vendor reference, via the SECURITY DEFINER function."""
        ...


class PlatformUow(Protocol):
    async def list_tenants(
        self, limit: int, after: tuple[datetime, str] | None
    ) -> Sequence[TenantRecord]: ...
    async def create_tenant(self, tenant_id: str, slug: str, display_name: str) -> TenantRecord:
        """Raises SlugTakenError when the slug exists."""
        ...

    async def platform_audit(self, entry: AuditInput, target_tenant_id: str | None) -> None: ...


class Store(Protocol):
    def tenant(self, tenant_id: str) -> AbstractAsyncContextManager[TenantUow]: ...
    def unscoped(self) -> AbstractAsyncContextManager[UnscopedUow]: ...
    def platform(self) -> AbstractAsyncContextManager[PlatformUow]: ...
    async def ping(self) -> bool: ...
