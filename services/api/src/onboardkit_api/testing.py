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

from onboardkit_api.deps import Deps
from onboardkit_api.ratelimit import NoopRateLimiter, RateLimiter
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


class MemoryTenantUow:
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
    )
