"""Postgres implementation of the M2 review/appeal store methods (mixed into `SqlTenantUow`).

Every query runs in the caller's RLS-bound tenant transaction and also filters by tenant_id.
Queue reads use the `review_queue_open_*` partial indexes (keyset pagination on (due_at, id) or
(opened_at, id)). Integration-tested against Postgres in CI.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal, cast

from sqlalchemy import and_, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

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
from onboardkit_core.models import (
    AnalystDecision,
    Appeal,
    AppealStatement,
    AuditLog,
    CaseCheck,
    CaseMessage,
    CaseSignal,
    Decision,
    PolicyBundle,
    ReviewAssignment,
    ReviewQueueItem,
    ReviewSummary,
)


def _item(r: ReviewQueueItem) -> QueueItem:
    return QueueItem(
        id=r.id,
        case_id=r.case_id,
        kind="appeal" if r.kind == "appeal" else "review",
        opened_decision_id=r.opened_decision_id,
        appeal_id=r.appeal_id,
        industry_id=r.industry_id,
        region_id=r.region_id,
        country=r.country,
        segment=r.segment,
        reason_codes=list(r.reason_codes or []),
        has_injection_signal=r.has_injection_signal,
        opened_at=r.opened_at,
        due_at=r.due_at,
        assignee_sub=r.assignee_sub,
        assigned_at=r.assigned_at,
        closed_at=r.closed_at,
        closed_by_decision_id=r.closed_by_decision_id,
    )


def _decision(r: Decision) -> FullDecision:
    return FullDecision(
        id=r.id,
        tier=r.tier,
        risk_score=r.risk_score,
        reason_codes=list(r.reason_codes or []),
        condition_codes=list(r.condition_codes or []),
        monthly_limit_minor=r.monthly_limit_minor,
        currency=r.currency,
        legal_prohibition=r.legal_prohibition,
        template_id=r.template_id,
        bundle_hash=r.bundle_hash,
        bundle_version=r.bundle_version,
        decided_by_kind=r.decided_by_kind,
        decided_by=r.decided_by,
        inputs=r.inputs,
        inputs_sha256=r.inputs_sha256,
        supersedes_id=r.supersedes_id,
        created_at=r.created_at,
    )


class SqlReviewMixin:
    session: AsyncSession
    tenant_id: str

    async def list_queue(self, f: QueueFilter) -> Sequence[QueueItem]:
        q = ReviewQueueItem
        key = q.due_at if f.sort == "due_at" else q.opened_at
        conds: list[Any] = [q.tenant_id == self.tenant_id, q.closed_at.is_(None)]
        optional: list[tuple[Any, Any]] = [
            (f.kind, q.kind),
            (f.industry_id, q.industry_id),
            (f.region_id, q.region_id),
            (f.country, q.country),
            (f.segment, q.segment),
        ]
        conds += [col == value for value, col in optional if value is not None]
        if f.assignee == "":
            conds.append(q.assignee_sub.is_(None))
        elif f.assignee is not None:
            conds.append(q.assignee_sub == f.assignee)
        if f.due_before is not None:
            conds.append(q.due_at < f.due_before)
        if f.due_from is not None:
            conds.append(q.due_at >= f.due_from)
        if f.opened_before is not None:
            conds.append(q.opened_at <= f.opened_before)
        if f.opened_from is not None:
            conds.append(q.opened_at >= f.opened_from)
        if f.after is not None:
            ts, item_id = f.after
            conds.append(or_(key > ts, and_(key == ts, q.id > item_id)))
        rows = await self.session.execute(
            select(q).where(*conds).order_by(key, q.id).limit(f.limit)
        )
        return [_item(r) for r in rows.scalars()]

    async def queue_items_for_case(
        self, case_id: str, *, for_update: bool = False
    ) -> Sequence[QueueItem]:
        stmt = (
            select(ReviewQueueItem)
            .where(ReviewQueueItem.case_id == case_id, ReviewQueueItem.tenant_id == self.tenant_id)
            .order_by(ReviewQueueItem.opened_at, ReviewQueueItem.id)
        )
        if for_update:
            stmt = stmt.with_for_update()
        return [_item(r) for r in (await self.session.execute(stmt)).scalars()]

    async def set_assignee(self, item_id: str, assignee_sub: str | None, at: datetime) -> None:
        await self.session.execute(
            update(ReviewQueueItem)
            .where(ReviewQueueItem.id == item_id, ReviewQueueItem.tenant_id == self.tenant_id)
            .values(
                assignee_sub=assignee_sub,
                assigned_at=at if assignee_sub is not None else None,
                updated_at=at,
            )
        )

    async def close_item(self, item_id: str, decision_id: str, at: datetime) -> None:
        await self.session.execute(
            update(ReviewQueueItem)
            .where(
                ReviewQueueItem.id == item_id,
                ReviewQueueItem.tenant_id == self.tenant_id,
                ReviewQueueItem.closed_at.is_(None),
            )
            .values(closed_at=at, closed_by_decision_id=decision_id, updated_at=at)
        )

    async def insert_assignment(
        self, assignment_id: str, item_id: str, action: str, assignee_sub: str, actor_sub: str
    ) -> None:
        await self.session.execute(
            insert(ReviewAssignment).values(
                id=assignment_id,
                tenant_id=self.tenant_id,
                review_item_id=item_id,
                action=action,
                assignee_sub=assignee_sub,
                actor_sub=actor_sub,
            )
        )

    async def check_details(self, case_id: str) -> Sequence[CheckDetail]:
        rows = await self.session.execute(
            select(CaseCheck)
            .where(CaseCheck.case_id == case_id, CaseCheck.tenant_id == self.tenant_id)
            .order_by(CaseCheck.started_at, CaseCheck.check_name)
        )
        return [
            CheckDetail(
                r.check_name,
                r.status,
                r.provider,
                r.vendor_mode,
                r.vendor_ref,
                float(r.match_score) if r.match_score is not None else None,
                r.error_code,
                r.attempt,
                r.started_at,
                r.completed_at,
            )
            for r in rows.scalars()
        ]

    async def case_signals(self, case_id: str) -> Sequence[SignalRecord]:
        rows = await self.session.execute(
            select(CaseSignal)
            .where(CaseSignal.case_id == case_id, CaseSignal.tenant_id == self.tenant_id)
            .order_by(CaseSignal.detected_at, CaseSignal.id)
        )
        return [
            SignalRecord(
                r.id,
                r.code,
                r.source_kind,
                r.source_ref,
                r.source_url,
                r.excerpt,
                r.excerpt_truncated,
                r.content_sha256,
                r.detector,
                r.detected_at,
            )
            for r in rows.scalars()
        ]

    async def decisions_for_case(self, case_id: str) -> Sequence[FullDecision]:
        rows = await self.session.execute(
            select(Decision)
            .where(Decision.case_id == case_id, Decision.tenant_id == self.tenant_id)
            .order_by(Decision.created_at, Decision.id)
        )
        return [_decision(r) for r in rows.scalars()]

    async def insert_decision(self, case_id: str, d: FullDecision) -> None:
        await self.session.execute(
            insert(Decision).values(
                id=d.id,
                tenant_id=self.tenant_id,
                case_id=case_id,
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
                decided_by_kind=d.decided_by_kind,
                decided_by=d.decided_by,
                inputs=dict(d.inputs),
                inputs_sha256=d.inputs_sha256,
                supersedes_id=d.supersedes_id,
                created_at=d.created_at,
            )
        )

    async def analyst_decisions(self, item_ids: Sequence[str]) -> Sequence[AnalystDecisionRecord]:
        if not item_ids:
            return []
        rows = await self.session.execute(
            select(AnalystDecision)
            .where(
                AnalystDecision.review_item_id.in_(list(item_ids)),
                AnalystDecision.tenant_id == self.tenant_id,
            )
            .order_by(AnalystDecision.created_at, AnalystDecision.id)
        )
        return [
            AnalystDecisionRecord(
                id=r.id,
                review_item_id=r.review_item_id,
                stage=cast(Literal["final", "proposed", "confirmed", "rejected"], r.stage),
                outcome=cast(Literal["approve", "decline", "uphold", "overturn"], r.outcome),
                reason_code=r.reason_code,
                analyst_sub=r.analyst_sub,
                analyst_role=cast(Literal["analyst", "senior_analyst"], r.analyst_role),
                created_at=r.created_at,
                decision_id=r.decision_id,
                proposal_id=r.proposal_id,
                note=r.note,
                summary_id=r.summary_id,
                summary_agreement=r.summary_agreement,
            )
            for r in rows.scalars()
        ]

    async def insert_analyst_decision(self, a: AnalystDecisionRecord) -> None:
        await self.session.execute(
            insert(AnalystDecision).values(
                id=a.id,
                tenant_id=self.tenant_id,
                review_item_id=a.review_item_id,
                stage=a.stage,
                outcome=a.outcome,
                reason_code=a.reason_code,
                note=a.note,
                decision_id=a.decision_id,
                proposal_id=a.proposal_id,
                analyst_sub=a.analyst_sub,
                analyst_role=a.analyst_role,
                summary_id=a.summary_id,
                summary_agreement=a.summary_agreement,
                created_at=a.created_at,
            )
        )

    async def appeal_for_case(self, case_id: str) -> AppealRecord | None:
        r = (
            await self.session.execute(
                select(Appeal)
                .where(Appeal.case_id == case_id, Appeal.tenant_id == self.tenant_id)
                .order_by(Appeal.opened_at)
                .limit(1)
            )
        ).scalar_one_or_none()
        if r is None:
            return None
        return AppealRecord(
            r.id, r.case_id, r.appealed_decision_id, r.sla_business_days, r.opened_at, r.due_at
        )

    async def appeal_statements(self, appeal_id: str) -> Sequence[StatementRecord]:
        rows = await self.session.execute(
            select(AppealStatement)
            .where(
                AppealStatement.appeal_id == appeal_id, AppealStatement.tenant_id == self.tenant_id
            )
            .order_by(AppealStatement.created_at, AppealStatement.id)
        )
        return [StatementRecord(r.id, r.appeal_id, r.body, r.created_at) for r in rows.scalars()]

    async def insert_appeal_statement(self, statement_id: str, appeal_id: str, body: str) -> None:
        await self.session.execute(
            insert(AppealStatement).values(
                id=statement_id, tenant_id=self.tenant_id, appeal_id=appeal_id, body=body
            )
        )

    async def audit_for_case(self, case_id: str, limit: int) -> tuple[Sequence[AuditRecord], int]:
        where = (AuditLog.tenant_id == self.tenant_id, AuditLog.case_id == case_id)
        total = await self.session.scalar(select(func.count()).select_from(AuditLog).where(*where))
        rows = await self.session.execute(
            select(AuditLog).where(*where).order_by(AuditLog.seq.desc()).limit(limit)
        )
        entries = [
            AuditRecord(
                r.seq, r.occurred_at, r.actor_type, r.actor_id, r.action, r.object_type, r.object_id
            )
            for r in rows.scalars()
        ]
        return list(reversed(entries)), int(total or 0)

    async def latest_summary(self, item_id: str) -> SummaryRecord | None:
        r = (
            await self.session.execute(
                select(ReviewSummary)
                .where(
                    ReviewSummary.review_item_id == item_id,
                    ReviewSummary.tenant_id == self.tenant_id,
                )
                .order_by(ReviewSummary.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if r is None:
            return None
        return SummaryRecord(
            r.id,
            r.review_item_id,
            r.generator,
            r.model,
            r.prompt_version,
            r.claims,
            r.evidence_sha256,
            r.created_at,
        )

    async def policy_bundle(self, bundle_hash: str) -> str | None:
        r = await self.session.get(PolicyBundle, (self.tenant_id, bundle_hash))
        return r.canonical_json if r is not None else None

    async def insert_agent_message(
        self, message_id: str, case_id: str, template_id: str, body: str
    ) -> None:
        await self.session.execute(
            insert(CaseMessage).values(
                id=message_id,
                tenant_id=self.tenant_id,
                case_id=case_id,
                role="agent",
                body=body,
                template_id=template_id,
            )
        )
