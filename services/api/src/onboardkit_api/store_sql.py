"""Postgres implementation of the store ports (RLS-enforced; exercised by integration tests)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, insert, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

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
from onboardkit_api.store_sql_review import SqlReviewMixin
from onboardkit_core import audit as core_audit
from onboardkit_core.case_events import CaseEventRecord, append_case_event
from onboardkit_core.db import set_tenant
from onboardkit_core.models import (
    Case,
    CaseCheck,
    CaseEvent,
    CaseMessage,
    Decision,
    IdempotencyKey,
    Merchant,
    PaymentArtifact,
    Tenant,
    WebhookReceipt,
)

IDEMPOTENCY_TTL = timedelta(hours=24)


def _idem_where(scope: IdemScope) -> Any:
    return and_(
        IdempotencyKey.tenant_id == scope.tenant_id,
        IdempotencyKey.principal == scope.principal,
        IdempotencyKey.method == scope.method,
        IdempotencyKey.route == scope.route,
        IdempotencyKey.key == scope.key,
    )


def _decision(row: Decision) -> DecisionRecord:
    return DecisionRecord(
        id=row.id,
        tier=row.tier,
        template_id=row.template_id,
        monthly_limit_minor=row.monthly_limit_minor,
        currency=row.currency,
        condition_codes=list(row.condition_codes or []),
        bundle_version=row.bundle_version,
        created_at=row.created_at,
    )


def _event(row: CaseEvent) -> CaseEventRecord:
    return CaseEventRecord(
        row.tenant_id, row.case_id, row.seq, row.id, row.type, row.payload, row.occurred_at
    )


class SqlTenantUow(SqlReviewMixin):
    def __init__(self, session: AsyncSession, tenant_id: str) -> None:
        self.session = session
        self.tenant_id = tenant_id

    # ---------------------------------------------------------------- idempotency
    async def idem_insert(self, scope: IdemScope, request_sha256: str) -> bool:
        now = datetime.now(UTC)
        # An expired row is purged first so the key can be reused after 24 h.
        await self.session.execute(
            delete(IdempotencyKey).where(_idem_where(scope), IdempotencyKey.expires_at <= now)
        )
        stmt = (
            pg_insert(IdempotencyKey)
            .values(
                tenant_id=scope.tenant_id,
                principal=scope.principal,
                method=scope.method,
                route=scope.route,
                key=scope.key,
                request_sha256=request_sha256,
                status="in_progress",
                expires_at=now + IDEMPOTENCY_TTL,
            )
            .on_conflict_do_nothing()
        )
        result = await self.session.execute(stmt)
        return bool(getattr(result, "rowcount", 0))

    async def idem_get(self, scope: IdemScope) -> IdemRecord | None:
        row = (
            await self.session.execute(select(IdempotencyKey).where(_idem_where(scope)))
        ).scalar_one_or_none()
        if row is None:
            return None
        return IdemRecord(
            request_sha256=row.request_sha256,
            status="completed" if row.status == "completed" else "in_progress",
            response_status=row.response_status,
            response_headers=row.response_headers,
            response_body=row.response_body,
            expires_at=row.expires_at,
        )

    async def idem_complete(
        self, scope: IdemScope, status: int, headers: Mapping[str, str], body: Mapping[str, Any]
    ) -> None:
        await self.session.execute(
            update(IdempotencyKey)
            .where(_idem_where(scope))
            .values(
                status="completed",
                response_status=status,
                response_headers=dict(headers),
                response_body=dict(body),
            )
        )

    async def idem_claim_once(self, scope: IdemScope, marker: str) -> bool:
        row = (
            await self.session.execute(
                select(IdempotencyKey).where(_idem_where(scope)).with_for_update()
            )
        ).scalar_one_or_none()
        if row is None or row.status != "completed" or row.response_body is None:
            return False
        if row.response_body.get(marker):
            return False
        await self.session.execute(
            update(IdempotencyKey)
            .where(_idem_where(scope))
            .values(response_body={**row.response_body, marker: True})
        )
        return True

    # ---------------------------------------------------------------- merchants / cases
    async def create_merchant(self, merchant_id: str) -> None:
        await self.session.execute(
            insert(Merchant).values(id=merchant_id, tenant_id=self.tenant_id)
        )

    async def create_case(
        self, case_id: str, merchant_id: str, locale: str, workflow_id: str
    ) -> None:
        await self.session.execute(
            insert(Case).values(
                id=case_id,
                tenant_id=self.tenant_id,
                merchant_id=merchant_id,
                locale=locale,
                workflow_id=workflow_id,
            )
        )

    async def get_case(self, case_id: str, *, for_update: bool = False) -> CaseRecord | None:
        stmt = (
            select(Case, Merchant.claimed_at)
            .join(
                Merchant,
                and_(Merchant.tenant_id == Case.tenant_id, Merchant.id == Case.merchant_id),
            )
            .where(Case.id == case_id, Case.tenant_id == self.tenant_id)
        )
        if for_update:
            stmt = stmt.with_for_update(of=Case)
        row = (await self.session.execute(stmt)).one_or_none()
        if row is None:
            return None
        case, claimed_at = row
        return CaseRecord(
            id=case.id,
            tenant_id=case.tenant_id,
            merchant_id=case.merchant_id,
            status=case.status,
            locale=case.locale,
            profile=case.profile,
            profile_revision=case.profile_revision,
            profile_confirmed_at=case.profile_confirmed_at,
            bundle_version=case.bundle_version,
            required_checks=list(case.required_checks or []),
            integration=case.integration,
            event_seq=case.event_seq,
            live_at=case.live_at,
            ttft_seconds=float(case.ttft_seconds) if case.ttft_seconds is not None else None,
            created_at=case.created_at,
            updated_at=case.updated_at,
            claimed=claimed_at is not None,
            bundle_hash=case.bundle_hash,
            profile_confirmed_revision=case.profile_confirmed_revision,
        )

    async def update_case_profile(
        self, case_id: str, profile: Mapping[str, Any], revision: int, status: str
    ) -> None:
        await self.session.execute(
            update(Case)
            .where(Case.id == case_id, Case.tenant_id == self.tenant_id)
            .values(
                profile=dict(profile),
                profile_revision=revision,
                status=status,
                updated_at=datetime.now(UTC),
            )
        )

    async def set_case_status(self, case_id: str, status: str) -> None:
        await self.session.execute(
            update(Case)
            .where(Case.id == case_id, Case.tenant_id == self.tenant_id)
            .values(status=status, updated_at=datetime.now(UTC))
        )

    async def set_merchant_claim(
        self, merchant_id: str, email_token: str, *, claimed: bool
    ) -> None:
        values: dict[str, Any] = {"email_token": email_token}
        if claimed:
            values["claimed_at"] = datetime.now(UTC)
        await self.session.execute(
            update(Merchant)
            .where(Merchant.id == merchant_id, Merchant.tenant_id == self.tenant_id)
            .values(**values)
        )

    # ---------------------------------------------------------------- views
    async def list_checks(self, case_id: str) -> Sequence[CheckRecord]:
        rows = (
            await self.session.execute(
                select(CaseCheck)
                .where(CaseCheck.case_id == case_id, CaseCheck.tenant_id == self.tenant_id)
                .order_by(CaseCheck.started_at, CaseCheck.check_name)
            )
        ).scalars()
        return [CheckRecord(r.check_name, r.status, r.action_url, r.completed_at) for r in rows]

    async def latest_decision(self, case_id: str) -> DecisionRecord | None:
        row = (
            await self.session.execute(
                select(Decision)
                .where(Decision.case_id == case_id, Decision.tenant_id == self.tenant_id)
                .order_by(Decision.created_at.desc(), Decision.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return _decision(row) if row is not None else None

    async def decision_by_id(self, decision_id: str) -> DecisionRecord | None:
        row = (
            await self.session.execute(
                select(Decision).where(
                    Decision.id == decision_id, Decision.tenant_id == self.tenant_id
                )
            )
        ).scalar_one_or_none()
        return _decision(row) if row is not None else None

    async def latest_payment(self, case_id: str) -> PaymentRecord | None:
        row = (
            await self.session.execute(
                select(PaymentArtifact)
                .where(
                    PaymentArtifact.case_id == case_id,
                    PaymentArtifact.tenant_id == self.tenant_id,
                )
                .order_by(PaymentArtifact.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return PaymentRecord(
            row.status,
            row.approve_url,
            row.amount_minor,
            row.currency,
            row.sandbox,
            row.completed_at,
        )

    # ---------------------------------------------------------------- messages / events
    async def insert_message(self, message_id: str, case_id: str, role: str, body: str) -> None:
        await self.session.execute(
            insert(CaseMessage).values(
                id=message_id, tenant_id=self.tenant_id, case_id=case_id, role=role, body=body
            )
        )

    async def messages_by_ids(
        self, case_id: str, ids: Sequence[str]
    ) -> Mapping[str, MessageRecord]:
        if not ids:
            return {}
        rows = (
            await self.session.execute(
                select(CaseMessage).where(
                    CaseMessage.case_id == case_id,
                    CaseMessage.tenant_id == self.tenant_id,
                    CaseMessage.id.in_(list(ids)),
                )
            )
        ).scalars()
        return {r.id: MessageRecord(r.id, r.role, r.body, r.template_id) for r in rows}

    async def latest_agent_message(self, case_id: str, template_id: str) -> MessageRecord | None:
        row = (
            await self.session.execute(
                select(CaseMessage)
                .where(
                    CaseMessage.case_id == case_id,
                    CaseMessage.tenant_id == self.tenant_id,
                    CaseMessage.role == "agent",
                    CaseMessage.template_id == template_id,
                )
                .order_by(CaseMessage.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return MessageRecord(row.id, row.role, row.body, row.template_id) if row else None

    async def append_event(
        self, case_id: str, type_: str, payload: Mapping[str, Any]
    ) -> CaseEventRecord:
        return await append_case_event(
            self.session, tenant_id=self.tenant_id, case_id=case_id, type=type_, payload=payload
        )

    async def events_after(
        self, case_id: str, after_seq: int, limit: int
    ) -> Sequence[CaseEventRecord]:
        rows = (
            await self.session.execute(
                select(CaseEvent)
                .where(
                    CaseEvent.case_id == case_id,
                    CaseEvent.tenant_id == self.tenant_id,
                    CaseEvent.seq > after_seq,
                )
                .order_by(CaseEvent.seq)
                .limit(limit)
            )
        ).scalars()
        return [_event(r) for r in rows]

    # ---------------------------------------------------------------- audit / webhooks
    async def audit(self, entry: AuditInput) -> None:
        await core_audit.append_audit(
            self.session,
            tenant_id=self.tenant_id,
            actor_type=entry.actor_type,
            actor_id=entry.actor_id,
            action=entry.action,
            object_type=entry.object_type,
            object_id=entry.object_id,
            case_id=entry.case_id,
            bundle_hash=entry.bundle_hash,
            details=entry.details,
        )

    async def insert_webhook_receipt(
        self,
        provider: str,
        vendor_event_id: str,
        case_id: str,
        event_type: str,
        body_sha256: str,
    ) -> bool:
        result = await self.session.execute(
            pg_insert(WebhookReceipt)
            .values(
                provider=provider,
                vendor_event_id=vendor_event_id,
                tenant_id=self.tenant_id,
                case_id=case_id,
                event_type=event_type,
                body_sha256=body_sha256,
            )
            .on_conflict_do_nothing()
        )
        return bool(getattr(result, "rowcount", 0))

    async def get_webhook_receipt(
        self, provider: str, vendor_event_id: str
    ) -> WebhookReceiptRecord | None:
        row = (
            await self.session.execute(
                select(WebhookReceipt).where(
                    WebhookReceipt.provider == provider,
                    WebhookReceipt.vendor_event_id == vendor_event_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return WebhookReceiptRecord(
            row.provider, row.vendor_event_id, row.case_id, row.signalled_at is not None
        )

    async def mark_webhook_signalled(self, provider: str, vendor_event_id: str) -> None:
        await self.session.execute(
            update(WebhookReceipt)
            .where(
                WebhookReceipt.provider == provider,
                WebhookReceipt.vendor_event_id == vendor_event_id,
            )
            .values(signalled_at=datetime.now(UTC))
        )


class SqlUnscopedUow:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def resolve_vendor_ref(self, provider: str, ref: str) -> tuple[str, str] | None:
        row = (
            await self.session.execute(
                text("SELECT tenant_id, case_id FROM resolve_vendor_ref(:p, :r)"),
                {"p": provider, "r": ref},
            )
        ).one_or_none()
        return (str(row[0]), str(row[1])) if row is not None else None


class SqlPlatformUow:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_tenants(
        self, limit: int, after: tuple[datetime, str] | None
    ) -> Sequence[TenantRecord]:
        stmt = select(Tenant).order_by(Tenant.created_at, Tenant.id).limit(limit)
        if after is not None:
            ts, tid = after
            stmt = stmt.where(
                or_(Tenant.created_at > ts, and_(Tenant.created_at == ts, Tenant.id > tid))
            )
        rows = (await self.session.execute(stmt)).scalars()
        return [TenantRecord(r.id, r.slug, r.display_name, r.status, r.created_at) for r in rows]

    async def create_tenant(self, tenant_id: str, slug: str, display_name: str) -> TenantRecord:
        try:
            async with self.session.begin_nested():
                row = (
                    await self.session.execute(
                        insert(Tenant)
                        .values(id=tenant_id, slug=slug, display_name=display_name)
                        .returning(Tenant.created_at, Tenant.status)
                    )
                ).one()
        except IntegrityError as exc:
            raise SlugTakenError(slug) from exc
        return TenantRecord(tenant_id, slug, display_name, str(row[1]), row[0])

    async def platform_audit(self, entry: AuditInput, target_tenant_id: str | None) -> None:
        actor = entry.actor_type if entry.actor_type != "merchant" else "service"
        await core_audit.append_platform_audit(
            self.session,
            actor_type=actor,
            actor_id=entry.actor_id,
            action=entry.action,
            object_type=entry.object_type,
            object_id=entry.object_id,
            target_tenant_id=target_tenant_id,
            details=entry.details,
        )


class SqlStore:
    def __init__(
        self,
        app_sessions: async_sessionmaker[AsyncSession],
        platform_sessions: async_sessionmaker[AsyncSession],
    ) -> None:
        self._app = app_sessions
        self._platform = platform_sessions

    @asynccontextmanager
    async def tenant(self, tenant_id: str) -> AsyncIterator[SqlTenantUow]:
        async with self._app() as session, session.begin():
            await set_tenant(session, tenant_id)
            yield SqlTenantUow(session, tenant_id)

    @asynccontextmanager
    async def unscoped(self) -> AsyncIterator[SqlUnscopedUow]:
        async with self._app() as session, session.begin():
            yield SqlUnscopedUow(session)

    @asynccontextmanager
    async def platform(self) -> AsyncIterator[SqlPlatformUow]:
        async with self._platform() as session, session.begin():
            yield SqlPlatformUow(session)

    async def ping(self) -> bool:
        async with self._app() as session:
            await session.execute(text("SELECT 1"))
        return True
