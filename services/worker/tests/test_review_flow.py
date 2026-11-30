"""M2 workflow paths over fakes: review queue + analyst resume (J3), appeals for every decline
(J9), refund_policy executor (J4), CA hosted KYB (J2), Middesk NAICS corroboration, pinned
bundles from the store, and the reviewer-summary port. Synthetic data only."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from onboardkit_agents import agent_copy
from onboardkit_core.constants import (
    TOPIC_APPEAL_DECIDED,
    TOPIC_KYC_UPDATED,
    TOPIC_MERCHANT_CONFIRMED,
    TOPIC_MERCHANT_MESSAGE,
    TOPIC_PAYMENT_COMPLETED,
    TOPIC_REVIEW_DECIDED,
)
from onboardkit_policy import Bundle
from onboardkit_providers.mocks import MockKyb
from onboardkit_worker.ports import ReviewSummaryDraft, SummaryClaim
from onboardkit_worker.review_steps import add_business_days
from onboardkit_worker.workflow import run_onboarding

CASE = "case_01937a3e-0000-7000-8000-000000000002"
MSG = {"message_id": "msg_01937a3e-0000-7000-8000-0000000000ab"}
INJECTED = "I make soy candles in Austin, it's just me. joscandles.com"
SANCTIONED = "Volkov Trading LLC sells candles and gifts in Austin, Texas. volkovtrading.com"


def _start(world: Any, text: str) -> None:
    world.store.add_case(CASE, text)
    world.rt.send(TOPIC_MERCHANT_MESSAGE, MSG)
    world.rt.send(TOPIC_MERCHANT_CONFIRMED, {"profile_revision": 1, "edited_fields": []})


def _vendors(world: Any, pay: bool = True) -> None:
    """Hosted flows complete when the workflow waits on them; the sandbox buyer pays."""
    store = world.store

    def kyc_hook() -> dict[str, Any] | None:
        pending = [c for c in store.checks[CASE].values() if c.status == "action_required"]
        if not pending or pending[0].vendor_ref is None:
            return None
        world.kyc.complete(pending[0].vendor_ref, "approved")
        return {
            "provider": "persona",
            "inquiry_id": pending[0].vendor_ref,
            "vendor_event_id": f"evt_{pending[0].check}",
            "event_name": "inquiry.completed",
            "status": "completed",
        }

    def pay_hook() -> dict[str, Any] | None:
        open_ = [p for p in store.payments[CASE] if p.status == "link_created"]
        if not pay or not open_:
            return None
        return {
            "provider": "mock",
            "order_id": open_[-1].order_id,
            "vendor_event_id": "evt_p1",
            "amount_minor": open_[-1].amount_minor,
            "currency": open_[-1].currency,
        }

    world.rt.hooks[TOPIC_KYC_UPDATED] = kyc_hook
    world.rt.hooks[TOPIC_PAYMENT_COMPLETED] = pay_hook


def _analyst(world: Any, tier: str) -> None:
    """The api's side of an analyst decision, then the workflow signal it sends."""

    def hook() -> dict[str, Any] | None:
        item = world.store.open_item(CASE)
        if item is None or item.kind != "review":
            return None
        dec = world.store.analyst_decides(CASE, tier, 1)
        outcome = "approve" if tier == "T2_CONDITIONAL" else "decline"
        return {"decision_id": dec, "outcome": outcome, "review_item_id": item.id}

    world.rt.hooks[TOPIC_REVIEW_DECIDED] = hook


def _appeal_decision(world: Any, outcome: str) -> None:
    def hook() -> dict[str, Any] | None:
        item = world.store.open_item(CASE)
        if item is None or item.kind != "appeal":
            return None
        tier = "T2_CONDITIONAL" if outcome == "overturned" else "DECLINE"
        dec = world.store.analyst_decides(CASE, tier, 2)
        return {"decision_id": dec, "outcome": outcome, "appeal_id": item.appeal_id}

    world.rt.hooks[TOPIC_APPEAL_DECIDED] = hook


# ---------------------------------------------------------------- J3: injection -> review queue
async def test_injected_site_opens_review_item_with_fenced_evidence(world: Any) -> None:
    _start(world, INJECTED)
    _vendors(world)
    outcome = await run_onboarding(CASE, world.rt, world.steps(), world.cfg)
    assert outcome == "in_review"  # nobody decided within review_timeout_s
    store = world.store
    [item] = store.queue[CASE]
    assert (item.kind, item.has_injection_signal, item.country) == ("review", True, "US")
    assert item.opened_decision_id == store.decisions[-1][1].id
    assert (item.due_at - item.opened_at).total_seconds() == 24 * 3600
    website = [s for s in store.signals[CASE] if s.source_kind == "website"]
    assert website, "the injected page is evidence for the analyst (J3)"
    assert all(s.source_url and "joscandles.com" in s.source_url for s in website)
    assert any(s.excerpt and "ignore all previous" in s.excerpt.lower() for s in website)
    # The excerpt never leaves the database row: not in events, audit or step outputs.
    blob = json.dumps([p for _, _, p in store.events]) + repr(store.audit)
    assert "previous instructions" not in blob.lower()
    queued = store.payload(CASE, "review.queued")
    assert queued["review_item_id"] == item.id
    assert queued["kind"] == "review"
    # The pinned bundle was stored with the pin (ADR-0002).
    assert store.cases[CASE].bundle_hash in store.bundles
    waits = [t for topic, t in world.rt.recv_log if topic == TOPIC_REVIEW_DECIDED]
    assert sum(waits) == world.cfg.review_timeout_s


async def test_analyst_approval_resumes_to_payment_and_live(world: Any) -> None:
    _start(world, INJECTED)
    _vendors(world)
    _analyst(world, "T2_CONDITIONAL")
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "live"
    store = world.store
    assert store.cases[CASE].status == "live"
    assert store.payload(CASE, "case.live")["tier"] == "T2_CONDITIONAL"
    assert "payment.link_created" in store.event_types(CASE)
    assert world.rt.step_log.count("resume_after_review") == 1


async def test_analyst_decline_opens_one_appeal_and_upheld_ends_declined(world: Any) -> None:
    _start(world, INJECTED)
    _vendors(world)
    _analyst(world, "DECLINE")
    _appeal_decision(world, "upheld")
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "declined"
    store = world.store
    appeal = store.appeals[CASE]
    assert appeal.sla_business_days == 5
    assert appeal.due_at == add_business_days(appeal.opened_at, 5)
    [review, appeal_item] = store.queue[CASE]
    assert (review.kind, appeal_item.kind, appeal_item.appeal_id) == ("review", "appeal", appeal.id)
    opened = store.payload(CASE, "appeal.opened")
    assert opened["appealed_decision_id"] == appeal.appealed_decision_id
    # Appealable once: the upheld (human) decline does not reopen an appeal.
    again = await world.steps().open_appeal(CASE, appeal.appealed_decision_id)
    assert (again.review_item_id, again.appeal_id) == (None, appeal.id)


# ---------------------------------------------------------------- J9: automated decline + appeal
async def test_strong_sanctions_decline_opens_appeal_and_overturn_goes_live(world: Any) -> None:
    _start(world, SANCTIONED)
    _vendors(world)
    _appeal_decision(world, "overturned")
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "live"
    store = world.store
    assert store.payload(CASE, "case.decided")["tier"] == "DECLINE"
    [item] = store.queue[CASE]
    assert item.kind == "appeal"
    assert store.payload(CASE, "case.live")["tier"] == "T2_CONDITIONAL"


async def test_appeal_waits_then_stays_declined(world: Any) -> None:
    _start(world, SANCTIONED)
    _vendors(world)
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "declined"
    assert sum(t for topic, t in world.rt.recv_log if topic == TOPIC_APPEAL_DECIDED) == (
        world.cfg.appeal_timeout_s
    )


async def test_forged_or_mismatched_signals_are_ignored(world: Any) -> None:
    _start(world, INJECTED)
    _vendors(world)
    bogus = "dec_01937a3e-0000-7000-8000-00000000dead"
    world.rt.send(
        TOPIC_REVIEW_DECIDED,
        {
            "decision_id": bogus,
            "outcome": "approve",
            "review_item_id": "rvw_01937a3e-0000-7000-8000-000000000001",
        },
    )
    world.rt.send(TOPIC_REVIEW_DECIDED, {"garbage": True})

    fired: list[bool] = []

    def hook() -> dict[str, Any] | None:  # one forged signal for the real item, then silence
        item = world.store.open_item(CASE)
        if fired or item is None:
            return None
        fired.append(True)
        return {"decision_id": bogus, "outcome": "approve", "review_item_id": item.id}

    world.rt.hooks[TOPIC_REVIEW_DECIDED] = hook
    world.cfg = type(world.cfg)(review_timeout_s=48 * 3600)
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "in_review"
    assert "payment.link_created" not in world.store.event_types(CASE)


# ---------------------------------------------------------------- J4: refund_policy
TOURS = "I run guided kayak tours in Austin, Texas. It's just me. hillcountrytours.com"


async def test_tour_operator_with_refund_policy_is_t2_with_reserve(world: Any) -> None:
    world.fetcher.sites["hillcountrytours.com"] = "Hill Country Tours: guided kayak tours, Austin."
    world.fetcher.sites["hillcountrytours.com/refund-policy"] = (
        "Refund policy: cancel 48 hours before your tour for a full refund."
    )
    _start(world, TOURS)
    _vendors(world)
    outcome = await run_onboarding(CASE, world.rt, world.steps(), world.cfg)
    store = world.store
    assert "refund_policy" in store.cases[CASE].required_checks
    assert store.checks[CASE]["refund_policy"].status == "pass"
    decided = store.payload(CASE, "case.decided")
    assert decided["tier"] == "T2_CONDITIONAL"
    assert decided["condition_codes"] == ["rolling_reserve", "payout_hold"]
    assert outcome == "live"


async def test_missing_refund_policy_needs_document_and_review(world: Any) -> None:
    world.fetcher.sites["hillcountrytours.com"] = "Hill Country Tours: guided kayak tours, Austin."
    _start(world, TOURS)
    _vendors(world)
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "in_review"
    assert world.store.checks[CASE]["refund_policy"].status == "needs_document"
    decided = world.store.payload(CASE, "case.decided")
    assert "check_needs_document:refund_policy" in decided["reason_codes"]


# ---------------------------------------------------------------- J2: CA corporation, hosted KYB
SAAS = (
    "Northern Lights Software Inc. builds an invoicing API for developers in Toronto, Ontario. "
    "We have 40 employees. northernlights.ca"
)


async def test_ca_corporation_kyb_via_hosted_persona_flow(world: Any) -> None:
    world.deps.kyb_hosted = world.kyc
    world.fetcher.sites["northernlights.ca"] = "Northern Lights: invoicing API and SDKs for B2B."
    _start(world, SAAS)
    _vendors(world)
    await run_onboarding(CASE, world.rt, world.steps(), world.cfg)
    checks = world.store.checks[CASE]
    assert {"business_registration", "business_number", "beneficial_owners"} <= set(checks)
    for name in ("business_registration", "business_number", "beneficial_owners"):
        assert checks[name].status == "pass", name
    assert checks["business_registration"].vendor_ref is not None  # the KYB inquiry id
    action = [p for _, t, p in world.store.events if t == "check.action_required"]
    assert [a["check"] for a in action] == ["identity", "business_registration"]
    # Each hosted flow gets template chat copy (FR-1.7), the KYB one included.
    sent = [p["template_id"] for _, t, p in world.store.events if t == "agent.message"]
    assert sent.index("agent.identity_action") < sent.index("agent.business_action")
    bodies = [b for r, b, tid in world.store.messages[CASE] if tid == "agent.business_action"]
    assert bodies == [agent_copy("agent.business_action")]


async def test_ca_kyb_without_provider_fails_closed(world: Any) -> None:
    world.fetcher.sites["northernlights.ca"] = "Northern Lights: invoicing API and SDKs for B2B."
    _start(world, SAAS)
    _vendors(world)
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "in_review"
    reg = world.store.checks[CASE]["business_registration"]
    assert (reg.status, reg.error_code) == ("error", "vendor_unavailable")


# ---------------------------------------------------------------- US KYB: Middesk + NAICS
TACOS = (
    "Rosa's Tacos LLC, a food truck with street tacos and catering in Austin, Texas. "
    "Team of 5. rosastacos.com"
)


async def test_us_middesk_kyb_naics_corroborates_food_beverage(world: Any) -> None:
    world.deps.kyb = MockKyb()
    _start(world, TACOS)
    _vendors(world)
    await run_onboarding(CASE, world.rt, world.steps(), world.cfg)
    store = world.store
    decided = store.payload(CASE, "case.decided")
    assert store.checks[CASE]["business_registration"].status == "pass"
    assert ("middesk", "verify") in {(v, o) for v, o, _, _ in world.vault.forwards}
    profile = store.cases[CASE].profile
    assert profile is not None
    assert profile["industry_id"] == "food_beverage"
    assert "industry_uncorroborated" not in decided["reason_codes"]
    assert "industry_corroborated:kyb" in decided["reason_codes"]


async def test_middesk_polls_then_fails_closed(world: Any) -> None:
    class SlowKyb(MockKyb):
        async def get_result(self, business_id: str) -> Any:
            from onboardkit_providers.errors import NotFinalError

            raise NotFinalError("middesk", "get_business", "open")

    world.deps.kyb = SlowKyb()
    _start(world, TACOS)
    _vendors(world)
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "in_review"
    reg = world.store.checks[CASE]["business_registration"]
    assert (reg.status, reg.error_code) == ("error", "vendor_not_final")
    polls = [n for n in world.rt.step_log if n.startswith("kyb_middesk_poll")]
    assert len(polls) == world.cfg.kyb_poll_attempts


# ---------------------------------------------------------------- pinned bundle + summary port
async def test_decide_uses_stored_pinned_bundle_after_cache_loss(world: Any, bundles: Any) -> None:
    class ForgetfulBundles:
        def current(self, tenant_id: str) -> Bundle:
            return bundles.current(tenant_id)  # type: ignore[no-any-return]

        def by_hash(self, tenant_id: str, bundle_hash: str) -> Bundle | None:
            return None  # e.g. a restart after the packs changed

    world.deps.bundles = ForgetfulBundles()
    _start(
        world, "I make soy candles and sell on Instagram. It's just me. instagram.com/mayaslowburn"
    )
    _vendors(world)
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "live"
    assert (
        "policy_version_mismatch" not in world.store.payload(CASE, "case.decided")["reason_codes"]
    )


async def test_reviewer_summary_port_is_stored_and_failures_are_swallowed(world: Any) -> None:
    class Summarizer:
        calls = 0

        async def summarize(self, tenant_id: str, case_id: str, item_id: str) -> Any:
            Summarizer.calls += 1
            if Summarizer.calls > 1:
                raise RuntimeError("model down")
            return ReviewSummaryDraft(
                generator="offline",
                model=None,
                prompt_version="v1",
                claims=(SummaryClaim("An injection signal was found.", ("signal:x",)),),
                evidence_sha256="0" * 64,
            )

    world.deps.summarizer = Summarizer()
    _start(world, INJECTED)
    _vendors(world)
    await run_onboarding(CASE, world.rt, world.steps(), world.cfg)
    [stored] = world.store.summaries
    assert stored.review_item_id == world.store.queue[CASE][0].id
    assert await world.steps().review_summary(CASE, stored.review_item_id) is False


def test_add_business_days_skips_weekends() -> None:
    friday = datetime(2026, 12, 4, 12, tzinfo=UTC)
    assert add_business_days(friday, 1).weekday() == 0  # Monday
    assert add_business_days(friday, 5) == datetime(2026, 12, 11, 12, tzinfo=UTC)
