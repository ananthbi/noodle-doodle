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
from typing import Any, Literal, cast

import structlog
from sqlalchemy import and_, func, select, update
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
from onboardkit_core.models import (
    Appeal,
    Case,
    CaseCheck,
    CaseMessage,
    CaseSignal,
    PaymentArtifact,
    PolicyBundle,
    ReviewQueueItem,
    ReviewSummary,
)
from onboardkit_core.models import Decision as DecisionRow
from onboardkit_worker.ports import (
    AppealRow,
    CaseFactsRow,
    CaseRow,
    CaseStatus,
    CheckNotTerminal,
    CheckRow,
    Guard,
    Mutation,
    NoAppealOnCase,
    NoDecisionWithInputs,
    NoOpenPayment,
    NoOpenReviewItem,
    NotPinned,
    PaymentRow,
    ReviewItemRow,
    RevisionIs,
    SignalInsert,
    SignalRefRow,
    StatusIn,
)
from onboardkit_worker.ports import (
    DecisionRow as DecisionView,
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

    # ------------------------------------------------------------ M2 reads
    @staticmethod
    def _decision_view(d: DecisionRow) -> DecisionView:
        return DecisionView(
            id=d.id,
            tier=d.tier,
            reason_codes=tuple(d.reason_codes or ()),
            decided_by_kind=d.decided_by_kind,
            bundle_hash=d.bundle_hash,
            inputs=d.inputs,
            risk_score=d.risk_score,
        )

    async def latest_decision(self, tenant_id: str, case_id: str) -> DecisionView | None:
        async with tenant_session(self._sm, tenant_id) as s:
            row = (
                await s.execute(
                    select(DecisionRow)
                    .where(DecisionRow.case_id == case_id)
                    .order_by(DecisionRow.created_at.desc(), DecisionRow.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            return self._decision_view(row) if row is not None else None

    async def get_decision(
        self, tenant_id: str, case_id: str, decision_id: str
    ) -> DecisionView | None:
        async with tenant_session(self._sm, tenant_id) as s:
            row = (
                await s.execute(
                    select(DecisionRow).where(
                        DecisionRow.case_id == case_id, DecisionRow.id == decision_id
                    )
                )
            ).scalar_one_or_none()
            return self._decision_view(row) if row is not None else None

    async def get_open_review_item(self, tenant_id: str, case_id: str) -> ReviewItemRow | None:
        async with tenant_session(self._sm, tenant_id) as s:
            row = (
                await s.execute(
                    select(ReviewQueueItem).where(
                        ReviewQueueItem.case_id == case_id, ReviewQueueItem.closed_at.is_(None)
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            kind: Literal["review", "appeal"] = "appeal" if row.kind == "appeal" else "review"
            return ReviewItemRow(row.id, kind, row.appeal_id, row.opened_decision_id)

    async def get_appeal(self, tenant_id: str, case_id: str) -> AppealRow | None:
        async with tenant_session(self._sm, tenant_id) as s:
            row = (
                (
                    await s.execute(
                        select(Appeal).where(Appeal.case_id == case_id).order_by(Appeal.opened_at)
                    )
                )
                .scalars()
                .first()
            )
            return AppealRow(row.id, row.appealed_decision_id, row.due_at) if row else None

    async def get_policy_bundle(self, tenant_id: str, bundle_hash: str) -> str | None:
        async with tenant_session(self._sm, tenant_id) as s:
            row = await s.get(PolicyBundle, (tenant_id, bundle_hash))
            return row.canonical_json if row is not None else None

    async def signal_codes(self, tenant_id: str, case_id: str) -> frozenset[str]:
        async with tenant_session(self._sm, tenant_id) as s:
            rows = await s.execute(
                select(CaseSignal.code).where(CaseSignal.case_id == case_id).distinct()
            )
            return frozenset(r[0] for r in rows)

    # ------------------------------------------------------------ reviewer summary reads
    async def case_facts(self, tenant_id: str, case_id: str) -> CaseFactsRow | None:
        """Selects allowlisted profile keys server-side: identifying text never leaves the DB."""
        p = Case.profile
        async with tenant_session(self._sm, tenant_id) as s:
            row = (
                await s.execute(
                    select(
                        p["industry_id"].astext,
                        p["industry_confidence"].astext,
                        p["segment"].astext,
                        p["country"].astext,
                        p["channels"],
                        p["web_url"].astext.is_not(None),
                        Case.bundle_hash,
                        Case.required_checks,
                    ).where(Case.id == case_id)
                )
            ).one_or_none()
            if row is None:
                return None
            industry, confidence, segment, country, channels, has_url, bundle, required = row
            try:
                conf = float(confidence) if confidence is not None else None
            except ValueError:
                conf = None
            return CaseFactsRow(
                industry_id=industry,
                industry_confidence=conf,
                segment=segment,
                country=country,
                channels=tuple(c for c in channels or () if isinstance(c, str)),
                has_web_url=bool(has_url),
                bundle_hash=bundle,
                required_checks=tuple(required or ()),
            )

    async def signal_refs(self, tenant_id: str, case_id: str) -> tuple[SignalRefRow, ...]:
        async with tenant_session(self._sm, tenant_id) as s:
            rows = await s.execute(
                select(CaseSignal.id, CaseSignal.code, CaseSignal.source_kind, CaseSignal.detector)
                .where(CaseSignal.case_id == case_id)
                .order_by(CaseSignal.detected_at, CaseSignal.id)
            )
            return tuple(SignalRefRow(*r) for r in rows)

    async def engine_decision(self, tenant_id: str, case_id: str) -> DecisionView | None:
        async with tenant_session(self._sm, tenant_id) as s:
            row = (
                await s.execute(
                    select(DecisionRow)
                    .where(
                        DecisionRow.case_id == case_id,
                        DecisionRow.decided_by_kind == "policy_engine",
                    )
                    .order_by(DecisionRow.created_at.desc(), DecisionRow.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            return self._decision_view(row) if row is not None else None

    async def _insert_signal(
        self, s: AsyncSession, tenant_id: str, case_id: str, sig: SignalInsert
    ) -> None:
        """Append unless an identical-source signal exists (case_signals is append-only)."""

        def same(col: Any, value: str | None) -> Any:
            return col.is_(None) if value is None else col == value

        exists = await s.scalar(
            select(func.count())
            .select_from(CaseSignal)
            .where(
                and_(
                    CaseSignal.case_id == case_id,
                    CaseSignal.code == sig.code,
                    CaseSignal.source_kind == sig.source_kind,
                    CaseSignal.detector == sig.detector,
                    same(CaseSignal.source_ref, sig.source_ref),
                    same(CaseSignal.source_url, sig.source_url),
                )
            )
        )
        if exists:
            return
        s.add(
            CaseSignal(
                id=sig.id,
                tenant_id=tenant_id,
                case_id=case_id,
                code=sig.code,
                source_kind=sig.source_kind,
                source_ref=sig.source_ref,
                source_url=sig.source_url,
                excerpt=sig.excerpt,
                excerpt_truncated=sig.excerpt_truncated,
                content_sha256=sig.content_sha256,
                detector=sig.detector,
            )
        )

    async def _apply_m2(self, s: AsyncSession, m: Mutation) -> None:
        if m.bundle_insert is not None:
            b = m.bundle_insert
            await s.execute(
                pg_insert(PolicyBundle)
                .values(
                    tenant_id=m.tenant_id,
                    bundle_hash=b.bundle_hash,
                    bundle_version=b.bundle_version,
                    canonical_json=b.canonical_json,
                )
                .on_conflict_do_nothing()
            )
        for sig in m.signals:
            await self._insert_signal(s, m.tenant_id, m.case_id, sig)
        if m.appeal is not None:
            a = m.appeal
            s.add(
                Appeal(
                    id=a.id,
                    tenant_id=m.tenant_id,
                    case_id=m.case_id,
                    appealed_decision_id=a.appealed_decision_id,
                    sla_business_days=a.sla_business_days,
                    opened_at=a.opened_at,
                    due_at=a.due_at,
                )
            )
            await s.flush()
        if m.review_item is not None:
            r = m.review_item
            s.add(
                ReviewQueueItem(
                    id=r.id,
                    tenant_id=m.tenant_id,
                    case_id=m.case_id,
                    kind=r.kind,
                    opened_decision_id=r.opened_decision_id,
                    appeal_id=r.appeal_id,
                    industry_id=r.industry_id,
                    region_id=r.region_id,
                    country=r.country,
                    segment=r.segment,
                    reason_codes=list(r.reason_codes),
                    has_injection_signal=r.has_injection_signal,
                    opened_at=r.opened_at,
                    due_at=r.due_at,
                )
            )
            await s.flush()
        if m.summary is not None:
            sm, draft = m.summary, m.summary.draft
            s.add(
                ReviewSummary(
                    id=sm.id,
                    tenant_id=m.tenant_id,
                    review_item_id=sm.review_item_id,
                    generator=draft.generator,
                    model=draft.model,
                    prompt_version=draft.prompt_version,
                    claims=[{"text": c.text, "citations": list(c.citations)} for c in draft.claims],
                    evidence_sha256=draft.evidence_sha256,
                )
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
        if isinstance(g, NoOpenReviewItem):
            n = await s.scalar(
                select(func.count())
                .select_from(ReviewQueueItem)
                .where(ReviewQueueItem.case_id == case.id, ReviewQueueItem.closed_at.is_(None))
            )
            return not n
        if isinstance(g, NoAppealOnCase):
            n = await s.scalar(
                select(func.count()).select_from(Appeal).where(Appeal.case_id == case.id)
            )
            return not n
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
            await self._apply_m2(s, m)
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
