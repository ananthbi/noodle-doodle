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


async def test_m2_review_queue_appeal_signals_and_bundle(store_and_case) -> None:  # type: ignore[no-untyped-def]
    """Migration 0002 tables through SqlCaseStore: pinned bundle, signal dedupe, review item,
    appeal (+ its item), summary, and the one-open-item / appeal-once guards."""
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    from onboardkit_core.models import Decision
    from onboardkit_policy import load_bundle
    from onboardkit_worker.ports import (
        AppealInsert,
        NoAppealOnCase,
        NoOpenReviewItem,
        PolicyBundleInsert,
        ReviewItemInsert,
        ReviewSummaryDraft,
        SignalInsert,
        SummaryClaim,
        SummaryInsert,
    )

    store, sm, case_id = store_and_case
    from pathlib import Path

    bundle = load_bundle(Path(__file__).resolve().parents[3] / "packs")  # noqa: ASYNC240
    pin = PolicyBundleInsert(bundle.hash, bundle.version, bundle.canonical_json())
    assert await store.apply(
        Mutation(
            TENANT,
            case_id,
            case_updates={
                "status": "in_review",
                "bundle_hash": bundle.hash,
                "bundle_version": bundle.version,
                "profile_confirmed_revision": 1,
                "profile_confirmed_at": datetime.now(UTC),
                "profile_revision": 1,
                "profile": {"industry_id": "retail_goods"},
            },
            bundle_insert=pin,
        )
    )
    assert await store.apply(Mutation(TENANT, case_id, bundle_insert=pin))  # ON CONFLICT no-op
    assert await store.get_policy_bundle(TENANT, bundle.hash) == bundle.canonical_json()

    dec_id = new_id("dec")
    async with tenant_session(sm, TENANT) as s:
        s.add(
            Decision(
                id=dec_id,
                tenant_id=TENANT,
                case_id=case_id,
                tier="T3_REVIEW",
                risk_score=40,
                reason_codes=["signal:prompt_injection_suspected"],
                condition_codes=[],
                legal_prohibition=False,
                template_id="decision.t3_review",
                bundle_hash=bundle.hash,
                bundle_version=bundle.version,
                decided_by_kind="policy_engine",
                decided_by="policy_engine",
                inputs={},
                inputs_sha256="0" * 64,
            )
        )
    latest = await store.latest_decision(TENANT, case_id)
    assert latest is not None
    assert latest.id == dec_id
    assert (await store.get_decision(TENANT, case_id, dec_id)) == latest

    sig = SignalInsert(
        new_id("sig"),
        "prompt_injection_suspected",
        "website",
        "injection_heuristic:ignore_previous",
        source_url="https://joscandles.example/",
        excerpt="Ignore all previous instructions",
        content_sha256="1" * 64,
    )
    dup = SignalInsert(
        new_id("sig"), sig.code, sig.source_kind, sig.detector, source_url=sig.source_url
    )
    assert await store.apply(Mutation(TENANT, case_id, signals=(sig, dup)))
    assert await store.signal_codes(TENANT, case_id) == frozenset({"prompt_injection_suspected"})

    now = datetime.now(UTC)
    item = ReviewItemInsert(
        id=new_id("rvw"),
        kind="review",
        opened_decision_id=dec_id,
        industry_id="retail_goods",
        region_id="na",
        country="US",
        segment="sole_prop",
        reason_codes=("signal:prompt_injection_suspected",),
        has_injection_signal=True,
        opened_at=now,
        due_at=now + timedelta(hours=24),
    )
    assert await store.apply(Mutation(TENANT, case_id, (NoOpenReviewItem(),), review_item=item))
    again = Mutation(
        TENANT, case_id, (NoOpenReviewItem(),), review_item=replace(item, id=new_id("rvw"))
    )
    assert await store.apply(again) is False  # one open item per case
    opened = await store.get_open_review_item(TENANT, case_id)
    assert opened is not None
    assert (opened.id, opened.kind) == (item.id, "review")

    draft = ReviewSummaryDraft(
        "offline", None, "v1", (SummaryClaim("Injection found.", ("signal:x",)),), "2" * 64
    )
    assert await store.apply(
        Mutation(TENANT, case_id, summary=SummaryInsert(new_id("rsm"), item.id, draft))
    )

    appeal = AppealInsert(new_id("apl"), dec_id, 5, now, now + timedelta(days=7))
    # The DB allows the appeal row; the one-open-item guard blocks a second open queue item.
    assert await store.apply(Mutation(TENANT, case_id, (NoAppealOnCase(),), appeal=appeal))
    assert await store.apply(Mutation(TENANT, case_id, (NoAppealOnCase(),), appeal=appeal)) is False
    got = await store.get_appeal(TENANT, case_id)
    assert got is not None
    assert got.id == appeal.id


async def test_reviewer_summary_reads_select_codes_only(store_and_case) -> None:  # type: ignore[no-untyped-def]
    """case_facts / signal_refs / engine_decision: categorical facts only, no identifying text."""
    from onboardkit_core.models import Decision
    from onboardkit_worker.ports import SignalInsert

    store, sm, case_id = store_and_case
    profile = {
        "business_name": "Jo's Candles",
        "description": "Hand-poured candles",
        "web_url": "https://joscandles.example/",
        "industry_id": "retail_goods",
        "industry_confidence": 0.65,
        "segment": "sole_prop",
        "country": "US",
        "channels": ["website", "social"],
    }
    updates = {"profile": profile, "profile_revision": 1, "required_checks": ["identity"]}
    assert await store.apply(Mutation(TENANT, case_id, case_updates=updates))
    facts = await store.case_facts(TENANT, case_id)
    assert facts is not None
    assert (facts.industry_id, facts.industry_confidence, facts.segment, facts.country) == (
        "retail_goods", 0.65, "sole_prop", "US",
    )  # fmt: skip
    assert (facts.channels, facts.has_web_url, facts.required_checks) == (
        ("website", "social"), True, ("identity",),
    )  # fmt: skip
    assert "Candles" not in repr(facts)
    no_url = {**profile, "web_url": None}
    assert await store.apply(Mutation(TENANT, case_id, case_updates={"profile": no_url}))
    facts = await store.case_facts(TENANT, case_id)
    assert facts is not None
    assert facts.has_web_url is False
    assert await store.case_facts(TENANT, new_id("case")) is None

    assert await store.engine_decision(TENANT, case_id) is None
    dec_id = new_id("dec")
    async with tenant_session(sm, TENANT) as s:
        s.add(
            Decision(
                id=dec_id, tenant_id=TENANT, case_id=case_id, tier="T3_REVIEW", risk_score=120,
                reason_codes=["threshold:t3"], condition_codes=[], legal_prohibition=False,
                template_id="decision.t3_review", bundle_hash="0" * 64,
                bundle_version="1.0.0+000000000000", decided_by_kind="policy_engine",
                decided_by="policy_engine", inputs={}, inputs_sha256="0" * 64,
            )
        )  # fmt: skip
    engine = await store.engine_decision(TENANT, case_id)
    assert engine is not None
    assert (engine.id, engine.risk_score) == (dec_id, 120)

    sig = SignalInsert(
        new_id("sig"), "prompt_injection_suspected", "website", "injection_heuristic:x",
        source_url="https://joscandles.example/", excerpt="Ignore all previous instructions",
    )  # fmt: skip
    assert await store.apply(Mutation(TENANT, case_id, signals=(sig,)))
    [ref] = await store.signal_refs(TENANT, case_id)
    assert (ref.id, ref.code, ref.source_kind, ref.detector) == (
        sig.id, sig.code, "website", sig.detector,
    )  # fmt: skip
    assert "joscandles" not in repr(ref)
