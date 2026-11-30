"""In-memory fakes of the api's ports for unit tests (no Postgres/Redis) and other lanes.

`MemoryStore` mimics the database semantics the handlers rely on: per-transaction rollback, tenant
isolation (every read filters by the uow's tenant, like RLS), unique keys for idempotency and
webhook receipts, and append-only case events with a per-case seq.
"""

from __future__ import annotations

import asyncio
import copy
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from onboardkit_api.authz import staff_tenant_resolver
from onboardkit_api.deps import Deps
from onboardkit_api.ratelimit import NoopRateLimiter, RateLimiter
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
from onboardkit_api.store import (
    AuditInput,
    CaseRecord,
    CheckRecord,
    DecisionRecord,
    IdemRecord,
    IdemScope,
    MessageRecord,
    PaymentRecord,
    SlugTakenError,
    TenantRecord,
    WebhookReceiptRecord,
)
from onboardkit_api.webhooks import WebhookFacts, WebhookSource
from onboardkit_core.audit import ZERO_HASH, AuditEntry, compute_hash
from onboardkit_core.auth import DevOidc
from onboardkit_core.case_events import CaseEventRecord, validate_payload
from onboardkit_core.constants import DEFAULT_TENANT_ID
from onboardkit_core.ids import new_id
from onboardkit_core.settings import Settings


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class _State:
    tenants: dict[str, TenantRecord] = field(default_factory=dict)
    merchants: dict[str, dict[str, Any]] = field(default_factory=dict)
    cases: dict[str, CaseRecord] = field(default_factory=dict)
    messages: dict[str, tuple[str, str, MessageRecord, datetime]] = field(default_factory=dict)
    events: list[CaseEventRecord] = field(default_factory=list)
    checks: list[tuple[str, str, CheckRecord]] = field(default_factory=list)
    decisions: list[tuple[str, str, DecisionRecord]] = field(default_factory=list)
    payments: list[tuple[str, str, PaymentRecord, str, str]] = field(default_factory=list)
    idem: dict[IdemScope, IdemRecord] = field(default_factory=dict)
    receipts: dict[tuple[str, str], tuple[str, WebhookReceiptRecord]] = field(default_factory=dict)
    audit: dict[str, list[tuple[AuditEntry, bytes, bytes]]] = field(default_factory=dict)
    platform_audit: list[AuditInput] = field(default_factory=list)
    # M2 review and appeals (tenant_id kept alongside each row, like RLS).
    queue: dict[str, tuple[str, QueueItem]] = field(default_factory=dict)
    assignments: list[tuple[str, str, str, str, str, str]] = field(default_factory=list)
    check_details: list[tuple[str, str, CheckDetail]] = field(default_factory=list)
    signals: list[tuple[str, str, SignalRecord]] = field(default_factory=list)
    full_decisions: list[tuple[str, str, FullDecision]] = field(default_factory=list)
    analyst: list[tuple[str, AnalystDecisionRecord]] = field(default_factory=list)
    appeals: list[tuple[str, AppealRecord]] = field(default_factory=list)
    statements: list[tuple[str, StatementRecord]] = field(default_factory=list)
    summaries: list[tuple[str, SummaryRecord]] = field(default_factory=list)
    bundles: dict[tuple[str, str], str] = field(default_factory=dict)


class _MemoryReviewUow:
    """M2 store methods of `MemoryTenantUow` (same tenant filtering as RLS)."""

    _s: _State
    tenant_id: str

    def _items(self) -> list[QueueItem]:
        return [i for t, i in self._s.queue.values() if t == self.tenant_id]

    async def list_queue(self, f: QueueFilter) -> Sequence[QueueItem]:
        def keep(i: QueueItem) -> bool:
            key = (i.due_at if f.sort == "due_at" else i.opened_at, i.id)
            checks = [
                i.closed_at is None,
                f.kind is None or i.kind == f.kind,
                f.industry_id is None or i.industry_id == f.industry_id,
                f.region_id is None or i.region_id == f.region_id,
                f.country is None or i.country == f.country,
                f.segment is None or i.segment == f.segment,
                f.assignee is None or (i.assignee_sub or "") == f.assignee,
                f.due_before is None or i.due_at < f.due_before,
                f.due_from is None or i.due_at >= f.due_from,
                f.opened_before is None or i.opened_at <= f.opened_before,
                f.opened_from is None or i.opened_at >= f.opened_from,
                f.after is None or key > f.after,
            ]
            return all(checks)

        rows = sorted(
            (i for i in self._items() if keep(i)),
            key=lambda i: (i.due_at if f.sort == "due_at" else i.opened_at, i.id),
        )
        return rows[: f.limit]

    async def queue_items_for_case(
        self, case_id: str, *, for_update: bool = False
    ) -> Sequence[QueueItem]:
        return sorted(
            (i for i in self._items() if i.case_id == case_id), key=lambda i: (i.opened_at, i.id)
        )

    def _update_item(self, item_id: str, **changes: Any) -> None:
        tenant, item = self._s.queue[item_id]
        if tenant == self.tenant_id:
            self._s.queue[item_id] = (tenant, replace(item, **changes))

    async def set_assignee(self, item_id: str, assignee_sub: str | None, at: datetime) -> None:
        self._update_item(
            item_id, assignee_sub=assignee_sub, assigned_at=at if assignee_sub else None
        )

    async def close_item(self, item_id: str, decision_id: str, at: datetime) -> None:
        self._update_item(item_id, closed_at=at, closed_by_decision_id=decision_id)

    async def insert_assignment(
        self, assignment_id: str, item_id: str, action: str, assignee_sub: str, actor_sub: str
    ) -> None:
        self._s.assignments.append(
            (self.tenant_id, assignment_id, item_id, action, assignee_sub, actor_sub)
        )

    async def check_details(self, case_id: str) -> Sequence[CheckDetail]:
        return [c for t, cid, c in self._s.check_details if t == self.tenant_id and cid == case_id]

    async def case_signals(self, case_id: str) -> Sequence[SignalRecord]:
        return [x for t, cid, x in self._s.signals if t == self.tenant_id and cid == case_id]

    async def decisions_for_case(self, case_id: str) -> Sequence[FullDecision]:
        return [d for t, cid, d in self._s.full_decisions if t == self.tenant_id and cid == case_id]

    async def insert_decision(self, case_id: str, d: FullDecision) -> None:
        if any(x.id == d.id for _, _, x in self._s.full_decisions):
            raise ValueError("unique violation: decision id")
        self._s.full_decisions.append((self.tenant_id, case_id, d))
        self._s.decisions.append(
            (
                self.tenant_id,
                case_id,
                DecisionRecord(
                    d.id,
                    d.tier,
                    d.template_id,
                    d.monthly_limit_minor,
                    d.currency,
                    list(d.condition_codes),
                    d.bundle_version,
                    d.created_at,
                ),
            )
        )

    async def analyst_decisions(self, item_ids: Sequence[str]) -> Sequence[AnalystDecisionRecord]:
        wanted = set(item_ids)
        return [a for t, a in self._s.analyst if t == self.tenant_id and a.review_item_id in wanted]

    async def insert_analyst_decision(self, a: AnalystDecisionRecord) -> None:
        taken = {(x.decision_id, x.proposal_id) for _, x in self._s.analyst}
        if a.decision_id and any(d == a.decision_id for d, _ in taken):
            raise ValueError("unique violation: analyst_decisions.decision_id")
        if a.proposal_id and any(p == a.proposal_id for _, p in taken):
            raise ValueError("unique violation: analyst_decisions.proposal_id")
        self._s.analyst.append((self.tenant_id, a))

    async def appeal_for_case(self, case_id: str) -> AppealRecord | None:
        found = [a for t, a in self._s.appeals if t == self.tenant_id and a.case_id == case_id]
        return found[0] if found else None

    async def appeal_statements(self, appeal_id: str) -> Sequence[StatementRecord]:
        return [
            x for t, x in self._s.statements if t == self.tenant_id and x.appeal_id == appeal_id
        ]

    async def insert_appeal_statement(self, statement_id: str, appeal_id: str, body: str) -> None:
        self._s.statements.append(
            (self.tenant_id, StatementRecord(statement_id, appeal_id, body, _now()))
        )

    async def audit_for_case(self, case_id: str, limit: int) -> tuple[Sequence[AuditRecord], int]:
        rows = [
            AuditRecord(
                e.seq, e.occurred_at, e.actor_type, e.actor_id, e.action, e.object_type,
                e.object_id,
            )
            for e, _, _ in self._s.audit.get(self.tenant_id, [])
            if e.case_id == case_id
        ]  # fmt: skip
        return rows[-limit:], len(rows)

    async def latest_summary(self, item_id: str) -> SummaryRecord | None:
        found = [
            x for t, x in self._s.summaries if t == self.tenant_id and x.review_item_id == item_id
        ]
        return found[-1] if found else None

    async def policy_bundle(self, bundle_hash: str) -> str | None:
        return self._s.bundles.get((self.tenant_id, bundle_hash))

    async def insert_agent_message(
        self, message_id: str, case_id: str, template_id: str, body: str
    ) -> None:
        self._s.messages[message_id] = (
            self.tenant_id,
            case_id,
            MessageRecord(message_id, "agent", body, template_id),
            _now(),
        )


class MemoryTenantUow(_MemoryReviewUow):
    def __init__(self, state: _State, tenant_id: str) -> None:
        self._s = state
        self.tenant_id = tenant_id

    # idempotency
    async def idem_insert(self, scope: IdemScope, request_sha256: str) -> bool:
        existing = self._s.idem.get(scope)
        if existing is not None and existing.expires_at > _now():
            return False
        self._s.idem[scope] = IdemRecord(
            request_sha256, "in_progress", None, None, None, _now() + timedelta(hours=24)
        )
        return True

    async def idem_get(self, scope: IdemScope) -> IdemRecord | None:
        return self._s.idem.get(scope) if scope.tenant_id == self.tenant_id else None

    async def idem_complete(
        self, scope: IdemScope, status: int, headers: Mapping[str, str], body: Mapping[str, Any]
    ) -> None:
        rec = self._s.idem[scope]
        self._s.idem[scope] = replace(
            rec,
            status="completed",
            response_status=status,
            response_headers=dict(headers),
            response_body=copy.deepcopy(dict(body)),
        )

    async def idem_claim_once(self, scope: IdemScope, marker: str) -> bool:
        rec = self._s.idem.get(scope) if scope.tenant_id == self.tenant_id else None
        if rec is None or rec.status != "completed" or rec.response_body is None:
            return False
        if rec.response_body.get(marker):
            return False
        self._s.idem[scope] = replace(rec, response_body={**rec.response_body, marker: True})
        return True

    # merchants / cases
    async def create_merchant(self, merchant_id: str) -> None:
        self._s.merchants[merchant_id] = {"tenant_id": self.tenant_id, "claimed": False}

    async def create_case(
        self, case_id: str, merchant_id: str, locale: str, workflow_id: str
    ) -> None:
        if self._s.merchants.get(merchant_id, {}).get("tenant_id") != self.tenant_id:
            raise ValueError("fk violation: merchant not in tenant")
        now = _now()
        self._s.cases[case_id] = CaseRecord(
            id=case_id,
            tenant_id=self.tenant_id,
            merchant_id=merchant_id,
            status="intake",
            locale=locale,
            profile=None,
            profile_revision=0,
            profile_confirmed_at=None,
            bundle_version=None,
            required_checks=[],
            integration=None,
            event_seq=0,
            live_at=None,
            ttft_seconds=None,
            created_at=now,
            updated_at=now,
            claimed=False,
        )

    def _case(self, case_id: str) -> CaseRecord | None:
        case = self._s.cases.get(case_id)
        return case if case is not None and case.tenant_id == self.tenant_id else None

    async def get_case(self, case_id: str, *, for_update: bool = False) -> CaseRecord | None:
        case = self._case(case_id)
        if case is None:
            return None
        claimed = bool(self._s.merchants.get(case.merchant_id, {}).get("claimed"))
        return replace(case, claimed=claimed)

    async def update_case_profile(
        self, case_id: str, profile: Mapping[str, Any], revision: int, status: str
    ) -> None:
        case = self._case(case_id)
        if case is not None:
            self._s.cases[case_id] = replace(
                case, profile=dict(profile), profile_revision=revision, status=status
            )

    async def set_case_status(self, case_id: str, status: str) -> None:
        case = self._case(case_id)
        if case is not None:
            self._s.cases[case_id] = replace(case, status=status)

    async def set_merchant_claim(
        self, merchant_id: str, email_token: str, *, claimed: bool
    ) -> None:
        row = self._s.merchants.get(merchant_id)
        if row is not None and row["tenant_id"] == self.tenant_id:
            row["email_token"] = email_token
            row["claimed"] = row.get("claimed", False) or claimed

    # views
    async def list_checks(self, case_id: str) -> Sequence[CheckRecord]:
        return [c for t, cid, c in self._s.checks if t == self.tenant_id and cid == case_id]

    async def latest_decision(self, case_id: str) -> DecisionRecord | None:
        found = [d for t, cid, d in self._s.decisions if t == self.tenant_id and cid == case_id]
        return found[-1] if found else None

    async def decision_by_id(self, decision_id: str) -> DecisionRecord | None:
        for t, _cid, d in self._s.decisions:
            if t == self.tenant_id and d.id == decision_id:
                return d
        return None

    async def latest_payment(self, case_id: str) -> PaymentRecord | None:
        found = [
            p for t, cid, p, _, _ in self._s.payments if t == self.tenant_id and cid == case_id
        ]
        return found[-1] if found else None

    # messages / events
    async def insert_message(self, message_id: str, case_id: str, role: str, body: str) -> None:
        if self._case(case_id) is None:
            raise ValueError("fk violation: case not in tenant")
        self._s.messages[message_id] = (
            self.tenant_id,
            case_id,
            MessageRecord(message_id, role, body, None),
            _now(),
        )

    async def messages_by_ids(
        self, case_id: str, ids: Sequence[str]
    ) -> Mapping[str, MessageRecord]:
        out: dict[str, MessageRecord] = {}
        for mid in ids:
            row = self._s.messages.get(mid)
            if row is not None and row[0] == self.tenant_id and row[1] == case_id:
                out[mid] = row[2]
        return out

    async def latest_agent_message(self, case_id: str, template_id: str) -> MessageRecord | None:
        found = [
            m
            for t, cid, m, _ in self._s.messages.values()
            if t == self.tenant_id and cid == case_id and m.role == "agent"
            and m.template_id == template_id
        ]  # fmt: skip
        return found[-1] if found else None

    async def append_event(
        self, case_id: str, type_: str, payload: Mapping[str, Any]
    ) -> CaseEventRecord:
        validate_payload(type_, payload)
        case = self._case(case_id)
        if case is None:
            raise ValueError("fk violation: case not in tenant")
        seq = case.event_seq + 1
        self._s.cases[case_id] = replace(case, event_seq=seq)
        record = CaseEventRecord(
            self.tenant_id, case_id, seq, new_id("evt"), type_, dict(payload), _now()
        )
        self._s.events.append(record)
        return record

    async def events_after(
        self, case_id: str, after_seq: int, limit: int
    ) -> Sequence[CaseEventRecord]:
        found = [
            e
            for e in self._s.events
            if e.tenant_id == self.tenant_id and e.case_id == case_id and e.seq > after_seq
        ]
        return sorted(found, key=lambda e: e.seq)[:limit]

    # audit / webhooks
    async def audit(self, entry: AuditInput) -> None:
        chain = self._s.audit.setdefault(self.tenant_id, [])
        prev = chain[-1][2] if chain else ZERO_HASH
        row = AuditEntry(
            tenant_id=self.tenant_id,
            seq=len(chain) + 1,
            occurred_at=_now(),
            actor_type=entry.actor_type,
            actor_id=entry.actor_id,
            action=entry.action,
            object_type=entry.object_type,
            object_id=entry.object_id,
            case_id=entry.case_id,
            bundle_hash=entry.bundle_hash,
            details=dict(entry.details),
        )
        chain.append((row, prev, compute_hash(prev, row.canonical_fields())))

    async def insert_webhook_receipt(
        self,
        provider: str,
        vendor_event_id: str,
        case_id: str,
        event_type: str,
        body_sha256: str,
    ) -> bool:
        key = (provider, vendor_event_id)
        if key in self._s.receipts:
            return False
        self._s.receipts[key] = (
            self.tenant_id,
            WebhookReceiptRecord(provider, vendor_event_id, case_id, False),
        )
        return True

    async def get_webhook_receipt(
        self, provider: str, vendor_event_id: str
    ) -> WebhookReceiptRecord | None:
        row = self._s.receipts.get((provider, vendor_event_id))
        return row[1] if row is not None and row[0] == self.tenant_id else None

    async def mark_webhook_signalled(self, provider: str, vendor_event_id: str) -> None:
        row = self._s.receipts.get((provider, vendor_event_id))
        if row is not None and row[0] == self.tenant_id:
            self._s.receipts[(provider, vendor_event_id)] = (
                row[0],
                replace(row[1], signalled=True),
            )


class MemoryUnscopedUow:
    def __init__(self, state: _State) -> None:
        self._s = state

    async def resolve_vendor_ref(self, provider: str, ref: str) -> tuple[str, str] | None:
        for tenant_id, case_id, _p, prov, order_id in self._s.payments:
            if prov == provider and order_id == ref:
                return tenant_id, case_id
        return None


class MemoryPlatformUow:
    def __init__(self, state: _State) -> None:
        self._s = state

    async def list_tenants(
        self, limit: int, after: tuple[datetime, str] | None
    ) -> Sequence[TenantRecord]:
        rows = sorted(self._s.tenants.values(), key=lambda t: (t.created_at, t.id))
        if after is not None:
            rows = [t for t in rows if (t.created_at, t.id) > after]
        return rows[:limit]

    async def create_tenant(self, tenant_id: str, slug: str, display_name: str) -> TenantRecord:
        if any(t.slug == slug for t in self._s.tenants.values()):
            raise SlugTakenError(slug)
        record = TenantRecord(tenant_id, slug, display_name, "active", _now())
        self._s.tenants[tenant_id] = record
        return record

    async def platform_audit(self, entry: AuditInput, target_tenant_id: str | None) -> None:
        self._s.platform_audit.append(entry)


class MemoryStore:
    def __init__(self) -> None:
        self.state = _State()
        self.state.tenants[DEFAULT_TENANT_ID] = TenantRecord(
            DEFAULT_TENANT_ID, "default", "Default tenant", "active", _now()
        )
        self.available = True
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def _txn(self) -> AsyncIterator[None]:
        if not self.available:
            raise ConnectionError("database unavailable")
        async with self._lock:
            snapshot = copy.deepcopy(self.state)
            try:
                yield
            except BaseException:
                self.state = snapshot
                raise

    @asynccontextmanager
    async def tenant(self, tenant_id: str) -> AsyncIterator[MemoryTenantUow]:
        async with self._txn():
            yield MemoryTenantUow(self.state, tenant_id)

    @asynccontextmanager
    async def unscoped(self) -> AsyncIterator[MemoryUnscopedUow]:
        async with self._txn():
            yield MemoryUnscopedUow(self.state)

    @asynccontextmanager
    async def platform(self) -> AsyncIterator[MemoryPlatformUow]:
        # Nested inside a tenant transaction for platform commands: share the outer lock.
        yield MemoryPlatformUow(self.state)

    async def ping(self) -> bool:
        if not self.available:
            raise ConnectionError("database unavailable")
        return True

    # ---- seeding helpers for tests (what the worker would write)
    def seed_payment(
        self, tenant_id: str, case_id: str, order_id: str, provider: str = "paypal"
    ) -> None:
        record = PaymentRecord(
            "link_created", "https://pay.example/approve", 100, "USD", True, None
        )
        self.state.payments.append((tenant_id, case_id, record, provider, order_id))

    def seed_agent_message(
        self, tenant_id: str, case_id: str, body: str, template_id: str | None = None
    ) -> str:
        mid = new_id("msg")
        self.state.messages[mid] = (
            tenant_id,
            case_id,
            MessageRecord(mid, "agent", body, template_id),
            _now(),
        )
        return mid

    def seed_decision(self, tenant_id: str, case_id: str, record: DecisionRecord) -> None:
        self.state.decisions.append((tenant_id, case_id, record))

    def seed_review(
        self,
        case_id: str,
        bundle: Any,
        *,
        kind: str = "review",
        tier: str = "T3_REVIEW",
        decided_by: str = "policy_engine",
        industry_id: str = "retail_goods",
        country: str = "US",
        segment: str = "sole_prop",
        inputs: dict[str, Any] | None = None,
        opened_at: datetime | None = None,
    ) -> QueueItem:
        """What the worker leaves behind for a T3 case (or a declined case's appeal): pinned
        bundle, decision, open work item (and the appeal row)."""
        case = self.state.cases[case_id]
        tenant = case.tenant_id
        now = opened_at or _now()
        self.state.bundles[(tenant, bundle.hash)] = bundle.canonical_json()
        status = "in_review" if kind == "review" else "declined"
        self.state.cases[case_id] = replace(
            case,
            status=status,
            bundle_hash=bundle.hash,
            bundle_version=bundle.version,
            profile_confirmed_at=now,
            profile_confirmed_revision=1,
            profile_revision=1,
            profile={
                "business_name": "Synthetic Co",
                "industry_id": industry_id,
                "industry_confidence": 0.9,
                "segment": segment,
                "country": country,
                "channels": ["website"],
            },
        )
        dec = FullDecision(
            id=new_id("dec"),
            tier=tier,
            risk_score=40,
            reason_codes=["signal:prompt_injection_suspected"] if kind == "review" else [
                "sanctions_strong_match"
            ],
            condition_codes=[],
            monthly_limit_minor=None,
            currency=None,
            legal_prohibition=tier == "DECLINE" and decided_by == "policy_engine",
            template_id="decision.t3_review" if tier == "T3_REVIEW" else (
                "decision.declined_legal" if decided_by == "policy_engine"
                else "decision.declined_after_review"
            ),
            bundle_hash=bundle.hash,
            bundle_version=bundle.version,
            decided_by_kind="policy_engine" if decided_by == "policy_engine" else "analyst",
            decided_by=decided_by,
            inputs=inputs or {},
            inputs_sha256="0" * 64,
            supersedes_id=None,
            created_at=now,
        )  # fmt: skip
        uow = MemoryTenantUow(self.state, tenant)
        self.state.full_decisions.append((tenant, case_id, dec))
        self.state.decisions.append(
            (tenant, case_id, DecisionRecord(
                dec.id, dec.tier, dec.template_id, None, None, [], dec.bundle_version, now
            ))
        )  # fmt: skip
        appeal_id = None
        if kind == "appeal":
            appeal = AppealRecord(new_id("apl"), case_id, dec.id, 5, now, now + timedelta(days=7))
            self.state.appeals.append((tenant, appeal))
            appeal_id = appeal.id
        item = QueueItem(
            id=new_id("rvw"),
            case_id=case_id,
            kind="appeal" if kind == "appeal" else "review",
            opened_decision_id=dec.id,
            appeal_id=appeal_id,
            industry_id=industry_id,
            region_id="na",
            country=country,
            segment=segment,
            reason_codes=list(dec.reason_codes),
            has_injection_signal=kind == "review",
            opened_at=now,
            due_at=now + (timedelta(hours=24) if kind == "review" else timedelta(days=7)),
        )
        self.state.queue[item.id] = (tenant, item)
        del uow
        return item

    def set_case(self, case_id: str, **changes: Any) -> None:
        self.state.cases[case_id] = replace(self.state.cases[case_id], **changes)

    def add_event(self, tenant_id: str, case_id: str, type_: str, payload: dict[str, Any]) -> int:
        case = self.state.cases[case_id]
        seq = case.event_seq + 1
        self.state.cases[case_id] = replace(case, event_seq=seq)
        self.state.events.append(
            CaseEventRecord(tenant_id, case_id, seq, new_id("evt"), type_, payload, _now())
        )
        return seq


@dataclass
class FakeWorkflows:
    started: list[tuple[str, str]] = field(default_factory=list)
    sent: list[tuple[str, str, dict[str, Any], str]] = field(default_factory=list)
    fail: bool = False

    async def start_onboarding(self, case_id: str, tenant_id: str) -> None:
        from onboardkit_api.workflows import WorkflowUnavailableError

        if self.fail:
            raise WorkflowUnavailableError
        self.started.append((case_id, tenant_id))

    async def send(
        self, case_id: str, topic: str, payload: Mapping[str, Any], idempotency_key: str
    ) -> None:
        from onboardkit_api.workflows import WorkflowUnavailableError

        if self.fail:
            raise WorkflowUnavailableError
        self.sent.append((case_id, topic, dict(payload), idempotency_key))


class _QueueSubscription:
    def __init__(self, queue: asyncio.Queue[int]) -> None:
        self._q = queue

    async def next_seq(self, timeout_s: float) -> int | None:
        try:
            return await asyncio.wait_for(self._q.get(), timeout=timeout_s)
        except TimeoutError:
            return None


class FakeBus:
    def __init__(self) -> None:
        self.published: list[CaseEventRecord] = []
        self._subs: dict[str, list[asyncio.Queue[int]]] = {}
        self.healthy = True

    @asynccontextmanager
    async def subscribe(self, case_id: str) -> AsyncIterator[_QueueSubscription]:
        queue: asyncio.Queue[int] = asyncio.Queue()
        self._subs.setdefault(case_id, []).append(queue)
        try:
            yield _QueueSubscription(queue)
        finally:
            self._subs[case_id].remove(queue)

    async def publish(self, record: CaseEventRecord) -> None:
        self.published.append(record)
        for queue in self._subs.get(record.case_id, []):
            queue.put_nowait(record.seq)

    async def ping(self) -> bool:
        if not self.healthy:
            raise ConnectionError("redis unavailable")
        return True


@dataclass
class FakeVault:
    calls: list[tuple[str, str, str]] = field(default_factory=list)
    fail: bool = False

    async def tokenize(self, tenant_id: str, subject_id: str, field: str, value: str) -> str:
        from onboardkit_api.vault_client import VaultUnavailableError

        if self.fail:
            raise VaultUnavailableError
        # The value itself is deliberately not recorded.
        self.calls.append((tenant_id, subject_id, field))
        return new_id("tok")


@dataclass
class FakeWebhookSource:
    """Signature = header `x-test-signature: valid`; body is JSON with id/type/ref/completed."""

    ref_providers: tuple[str, ...] = ("paypal", "mock")
    topic: str = "payment.completed"

    async def verify(self, headers: Mapping[str, str], body: bytes) -> bool:
        return headers.get("x-test-signature") == "valid"

    def extract(self, body: bytes) -> WebhookFacts:
        import json

        from onboardkit_api.webhooks import WebhookParseError

        try:
            data = json.loads(body)
            return WebhookFacts(
                vendor_event_id=str(data["id"]),
                event_type=str(data["type"]),
                vendor_ref=str(data["ref"]),
                topic=self.topic if data.get("completed", True) else None,
                signal_payload={"order_id": str(data["ref"]), "vendor_event_id": str(data["id"])},
            )
        except (ValueError, KeyError) as exc:
            raise WebhookParseError from exc


def idem() -> dict[str, str]:
    """A fresh Idempotency-Key header."""
    return {"Idempotency-Key": str(uuid.uuid4())}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def make_test_deps(
    *,
    settings: Settings | None = None,
    rate_limiter: RateLimiter | None = None,
    session_rate_limiter: RateLimiter | None = None,
    webhook_rate_limiter: RateLimiter | None = None,
    webhook_sources: Mapping[str, WebhookSource] | None = None,
    anonymous_tenant: Callable[[Any], str] | None = None,
) -> Deps:
    s = settings or Settings(env="test")
    dev = DevOidc(s.oidc_issuer, s.oidc_audience)
    return Deps(
        settings=s,
        store=MemoryStore(),
        workflows=FakeWorkflows(),
        bus=FakeBus(),
        vault=FakeVault(),
        webhook_sources=webhook_sources
        if webhook_sources is not None
        else {"paypal": FakeWebhookSource()},
        verify_staff=dev.verify,
        dev_oidc=dev,
        rate_limiter=rate_limiter or NoopRateLimiter(),
        session_rate_limiter=session_rate_limiter or NoopRateLimiter(),
        webhook_rate_limiter=webhook_rate_limiter or NoopRateLimiter(),
        anonymous_tenant=anonymous_tenant,
        staff_tenant=staff_tenant_resolver({}, allow_tid_claim=True),
    )
