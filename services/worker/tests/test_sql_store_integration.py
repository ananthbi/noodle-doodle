"""SqlCaseStore against a migrated Postgres (CI service container). Requires DATABASE_URL."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import select

from onboardkit_core.audit import verify_tenant_chain
from onboardkit_core.db import create_engine, create_sessionmaker, tenant_session
from onboardkit_core.ids import new_id
from onboardkit_core.models import Case, CaseEvent, CaseMessage, Merchant
from onboardkit_worker.adapters.sql_store import SqlCaseStore
from onboardkit_worker.ports import (
    AgentMessage,
    AuditSpec,
    CheckUpsert,
    EventSpec,
    Mutation,
    RevisionIs,
    StatusIn,
)

pytestmark = pytest.mark.integration
TENANT = "ten_default"


@pytest.fixture
async def store_and_case():  # type: ignore[no-untyped-def]
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.fail("DATABASE_URL is required for integration tests")
    engine = create_engine(url)
    sm = create_sessionmaker(engine)
    merchant_id, case_id = new_id("mrc"), new_id("case")
    async with tenant_session(sm, TENANT) as s:
        s.add(Merchant(id=merchant_id, tenant_id=TENANT))
        await s.flush()
        s.add(Case(id=case_id, tenant_id=TENANT, merchant_id=merchant_id))
        await s.flush()
        s.add(
            CaseMessage(
                id=new_id("msg"),
                tenant_id=TENANT,
                case_id=case_id,
                role="merchant",
                body="I make candles.",
            )
        )
    yield SqlCaseStore(sm, None), sm, case_id
    await engine.dispose()


async def test_apply_is_guarded_and_writes_events_and_audit(store_and_case) -> None:  # type: ignore[no-untyped-def]
    store, sm, case_id = store_and_case
    case = await store.get_case(TENANT, case_id)
    assert (case.status, case.profile_revision) == ("intake", 0)
    assert await store.merchant_text(TENANT, case_id) == "I make candles."

    msg_id = new_id("msg")
    m = Mutation(
        TENANT,
        case_id,
        (StatusIn(frozenset({"intake"})), RevisionIs(0)),
        case_updates={
            "profile": {"industry_id": "retail_goods"},
            "profile_revision": 1,
            "status": "awaiting_confirmation",
        },
        checks=(CheckUpsert(check="identity", status="pending"),),
        agent_messages=(AgentMessage(msg_id, "agent.draft_ready", "Thanks!"),),
        events=(
            EventSpec("profile.drafted", {"case_id": case_id, "profile_revision": 1}),
            EventSpec("agent.message", {"message_id": msg_id, "template_id": "agent.draft_ready"}),
        ),
        audit=(AuditSpec("profile.drafted", "case", case_id, {"profile_revision": 1}),),
    )
    assert await store.apply(m) is True
    assert await store.apply(m) is False  # guard consumed: re-execution is a no-op

    case = await store.get_case(TENANT, case_id)
    assert (case.status, case.profile_revision) == ("awaiting_confirmation", 1)
    checks = await store.get_checks(TENANT, case_id)
    assert checks["identity"].status == "pending"
    async with tenant_session(sm, TENANT) as s:
        seqs = (
            (await s.execute(select(CaseEvent.seq).where(CaseEvent.case_id == case_id)))
            .scalars()
            .all()
        )
        assert sorted(seqs) == [1, 2]
        result = await verify_tenant_chain(s, TENANT)
        assert result.ok
