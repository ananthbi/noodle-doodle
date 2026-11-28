"""``CaseStore`` on the core database via onboardkit_core (models, tenant sessions, audit chain,
case events).

Each ``apply`` is one transaction under the case's RLS tenant context: lock the case row, check
guards, write, append case events (core allocates ``seq``) and audit entries (core hash chain),
commit, then publish the Redis notifications. Integration-tested against Postgres in CI.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from onboardkit_core.audit import append_audit
from onboardkit_core.case_events import (
    CaseEventRecord,
    Publisher,
    append_case_event,
    publish_case_event,
)
from onboardkit_core.db import tenant_session
from onboardkit_core.models import Case, CaseCheck, CaseMessage, PaymentArtifact
from onboardkit_core.models import Decision as DecisionRow
from onboardkit_worker.ports import (
    CaseRow,
    CaseStatus,
    CheckNotTerminal,
    CheckRow,
    Guard,
    Mutation,
    NoDecisionWithInputs,
    NoOpenPayment,
    NotPinned,
    PaymentRow,
    RevisionIs,
    StatusIn,
)

_log = structlog.get_logger("onboardkit_worker.store")
_IN_FLIGHT = ("pending", "action_required")


class RedisPublisher:
    """Adapts ``redis.asyncio.Redis`` to core's ``Publisher`` protocol."""

    def __init__(self, client: Any) -> None:
        self._client = client

    async def publish(self, channel: str, message: str) -> Any:
        return await self._client.publish(channel, message)


class SqlCaseStore:
    def __init__(
        self, sessionmaker: async_sessionmaker[AsyncSession], redis: Publisher | None
    ) -> None:
        self._sm = sessionmaker
        self._redis = redis

    async def get_case(self, tenant_id: str, case_id: str) -> CaseRow:
        async with tenant_session(self._sm, tenant_id) as s:
            c = (await s.execute(select(Case).where(Case.id == case_id))).scalar_one()
            return CaseRow(
                id=c.id,
                tenant_id=c.tenant_id,
                merchant_id=c.merchant_id,
                status=cast(CaseStatus, c.status),
                profile=c.profile,
                profile_revision=c.profile_revision,
                profile_confirmed_revision=c.profile_confirmed_revision,
                bundle_hash=c.bundle_hash,
                bundle_version=c.bundle_version,
                required_checks=tuple(c.required_checks or ()),
                created_at=c.created_at,
            )

    async def merchant_text(self, tenant_id: str, case_id: str) -> str:
        async with tenant_session(self._sm, tenant_id) as s:
            rows = await s.execute(
                select(CaseMessage.body)
                .where(CaseMessage.case_id == case_id, CaseMessage.role == "merchant")
                .order_by(CaseMessage.created_at, CaseMessage.id)
            )
            return "\n".join(r[0] for r in rows)

    async def get_checks(self, tenant_id: str, case_id: str) -> Mapping[str, CheckRow]:
        async with tenant_session(self._sm, tenant_id) as s:
            rows = (
                await s.execute(select(CaseCheck).where(CaseCheck.case_id == case_id))
            ).scalars()
            return {
                r.check_name: CheckRow(
                    check=r.check_name,
                    status=r.status,
                    provider=r.provider,
                    vendor_ref=r.vendor_ref,
                    action_url=r.action_url,
                    match_score=float(r.match_score) if r.match_score is not None else None,
                    error_code=r.error_code,
                    attempt=r.attempt,
                )
                for r in rows
            }

    async def get_open_payment(self, tenant_id: str, case_id: str) -> PaymentRow | None:
        async with tenant_session(self._sm, tenant_id) as s:
            p = (
                await s.execute(
                    select(PaymentArtifact)
                    .where(
                        PaymentArtifact.case_id == case_id, PaymentArtifact.status == "link_created"
                    )
                    .order_by(PaymentArtifact.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if p is None:
                return None
            return PaymentRow(
                p.id,
                p.provider,
                p.order_id,
                p.amount_minor,
                p.currency,
                p.approve_url,
                p.sandbox,
                p.status,
            )

    async def _guard_ok(self, s: AsyncSession, case: Case, g: Guard) -> bool:
        if isinstance(g, StatusIn):
            return case.status in g.statuses
        if isinstance(g, RevisionIs):
            return case.profile_revision == g.revision
        if isinstance(g, CheckNotTerminal):
            row = await s.get(CaseCheck, (case.id, g.check))
            return row is None or row.status in _IN_FLIGHT
        if isinstance(g, NoDecisionWithInputs):
            n = await s.scalar(
                select(func.count())
                .select_from(DecisionRow)
                .where(DecisionRow.case_id == case.id, DecisionRow.inputs_sha256 == g.inputs_sha256)
            )
            return not n
        if isinstance(g, NoOpenPayment):
            n = await s.scalar(
                select(func.count())
                .select_from(PaymentArtifact)
                .where(PaymentArtifact.case_id == case.id, PaymentArtifact.status == "link_created")
            )
            return not n
        if isinstance(g, NotPinned):
            return case.bundle_hash is None
        raise TypeError(f"unknown guard {g!r}")

    async def apply(self, m: Mutation) -> bool:
        records: list[CaseEventRecord] = []
        now = datetime.now(UTC)
        async with tenant_session(self._sm, m.tenant_id) as s:
            case = (
                await s.execute(select(Case).where(Case.id == m.case_id).with_for_update())
            ).scalar_one()
            for g in m.guards:
                if not await self._guard_ok(s, case, g):
                    return False
            for key, value in m.case_updates.items():
                if key == "ttft_seconds" and value is not None:
                    value = Decimal(str(value))
                setattr(case, key, value)
            if m.case_updates:
                case.updated_at = now
            for c in m.checks:
                values: dict[str, Any] = {
                    "tenant_id": m.tenant_id,
                    "case_id": m.case_id,
                    "check_name": c.check,
                    "status": c.status,
                    "provider": c.provider,
                    "vendor_mode": c.vendor_mode,
                    "vendor_ref": c.vendor_ref,
                    "action_url": c.action_url,
                    "match_score": Decimal(str(c.match_score))
                    if c.match_score is not None
                    else None,
                    "error_code": c.error_code,
                    "attempt": c.attempt,
                    "completed_at": now if c.completed else None,
                    "updated_at": now,
                }
                update_cols = {
                    k: v
                    for k, v in values.items()
                    if k not in ("tenant_id", "case_id", "check_name")
                }
                if c.vendor_ref is None:
                    update_cols.pop("vendor_ref")
                    update_cols.pop("action_url")
                await s.execute(
                    pg_insert(CaseCheck)
                    .values(**values)
                    .on_conflict_do_update(
                        index_elements=["case_id", "check_name"], set_=update_cols
                    )
                )
            if m.decision is not None:
                d = m.decision
                s.add(
                    DecisionRow(
                        id=d.id,
                        tenant_id=m.tenant_id,
                        case_id=m.case_id,
                        tier=d.tier,
                        risk_score=d.risk_score,
                        reason_codes=list(d.reason_codes),
                        condition_codes=list(d.condition_codes),
                        monthly_limit_minor=d.monthly_limit_minor,
                        currency=d.currency,
                        legal_prohibition=d.legal_prohibition,
                        template_id=d.template_id,
                        bundle_hash=d.bundle_hash,
                        bundle_version=d.bundle_version,
                        decided_by_kind="policy_engine",
                        decided_by="policy_engine",
                        inputs=dict(d.inputs),
                        inputs_sha256=d.inputs_sha256,
                    )
                )
            if m.payment_insert is not None:
                p = m.payment_insert
                s.add(
                    PaymentArtifact(
                        id=p.id,
                        tenant_id=m.tenant_id,
                        case_id=m.case_id,
                        provider=p.provider,
                        order_id=p.order_id,
                        amount_minor=p.amount_minor,
                        currency=p.currency,
                        approve_url=p.approve_url,
                        sandbox=p.sandbox,
                    )
                )
            if m.payment_complete is not None:
                await s.execute(
                    update(PaymentArtifact)
                    .where(
                        PaymentArtifact.case_id == m.case_id,
                        PaymentArtifact.provider == m.payment_complete.provider,
                        PaymentArtifact.order_id == m.payment_complete.order_id,
                    )
                    .values(status="completed", completed_at=now)
                )
            for msg in m.agent_messages:
                s.add(
                    CaseMessage(
                        id=msg.id,
                        tenant_id=m.tenant_id,
                        case_id=m.case_id,
                        role="agent",
                        body=msg.body,
                        template_id=msg.template_id,
                    )
                )
            await s.flush()
            for e in m.events:
                records.append(
                    await append_case_event(
                        s, tenant_id=m.tenant_id, case_id=m.case_id, type=e.type, payload=e.payload
                    )
                )
            for a in m.audit:
                await append_audit(
                    s,
                    tenant_id=m.tenant_id,
                    actor_type="system",
                    actor_id="worker",
                    action=a.action,
                    object_type=a.object_type,
                    object_id=a.object_id,
                    case_id=m.case_id,
                    bundle_hash=a.bundle_hash,
                    details=dict(a.details),
                )
        if self._redis is not None:
            for rec in records:
                try:
                    await publish_case_event(self._redis, rec)
                except Exception as exc:  # best effort: SSE replays from case_events
                    _log.warning("case_event.publish_failed", error=type(exc).__name__)
        return True
