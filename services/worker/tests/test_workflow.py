"""Workflow logic end to end over fakes: J1 happy path, fail-closed paths, idempotent
re-execution."""

from __future__ import annotations

from typing import Any

from onboardkit_core.constants import (
    TOPIC_KYC_UPDATED,
    TOPIC_MERCHANT_CONFIRMED,
    TOPIC_MERCHANT_MESSAGE,
    TOPIC_PAYMENT_COMPLETED,
)
from onboardkit_worker.workflow import run_onboarding

J1_TEXT = (
    "I make soy candles and sell on Instagram and at the farmers market. It's just me. "
    "instagram.com/mayaslowburn"
)
CASE = "case_01937a3e-0000-7000-8000-000000000001"
MSG = {"message_id": "msg_01937a3e-0000-7000-8000-0000000000aa"}


def _wire_vendors(world: Any, case_id: str = CASE, pay: bool = True, kyc: bool = True) -> None:
    """Simulate the merchant finishing the hosted KYC flow and the sandbox buyer paying
    (webhooks)."""
    rt, store = world.rt, world.store

    def kyc_hook() -> dict[str, Any] | None:
        ref = store.checks[case_id].get("identity")
        if not kyc or ref is None or ref.vendor_ref is None:
            return None
        world.kyc.complete(ref.vendor_ref, "approved")
        return {
            "provider": "persona",
            "inquiry_id": ref.vendor_ref,
            "vendor_event_id": "evt_k1",
            "event_name": "inquiry.completed",
            "status": "completed",
        }

    def pay_hook() -> dict[str, Any] | None:
        open_ = [p for p in store.payments[case_id] if p.status == "link_created"]
        if not pay or not open_:
            return None
        return {
            "provider": "mock",
            "order_id": open_[-1].order_id,
            "vendor_event_id": "evt_p1",
            "amount_minor": 100,
            "currency": "USD",
        }

    rt.hooks[TOPIC_KYC_UPDATED] = kyc_hook
    rt.hooks[TOPIC_PAYMENT_COMPLETED] = pay_hook


def _start(world: Any, text: str, case_id: str = CASE) -> None:
    world.store.add_case(case_id, text)
    world.rt.send(TOPIC_MERCHANT_MESSAGE, MSG)
    world.rt.send(TOPIC_MERCHANT_CONFIRMED, {"profile_revision": 1, "edited_fields": []})


async def test_j1_happy_path_goes_live_with_ttft(world: Any) -> None:
    _start(world, J1_TEXT)
    _wire_vendors(world)
    world.clock.advance(0)
    outcome = await run_onboarding(CASE, world.rt, world.steps(), world.cfg)
    assert outcome == "live"

    store = world.store
    case = store.cases[CASE]
    assert case.status == "live"
    assert case.bundle_hash is not None
    assert case.bundle_version is not None
    assert set(case.required_checks) == {"identity", "sanctions", "web_presence", "tax_id"}
    assert store.extra[CASE]["ttft_seconds"] >= 0
    assert store.extra[CASE]["integration"]["primary"]["id"] == "payment_link"

    types = store.event_types(CASE)
    for expected in [
        "profile.drafted",
        "profile.confirmed",
        "check.action_required",
        "check.completed",
        "case.decided",
        "integration.recommended",
        "payment.link_created",
        "payment.completed",
        "case.live",
    ]:
        assert expected in types, expected
    assert (
        types.index("profile.drafted")
        < types.index("profile.confirmed")
        < types.index("case.decided")
    )
    assert types.index("payment.completed") < types.index("case.live")

    drafted = store.payload(CASE, "profile.drafted")
    assert (drafted["industry_id"], drafted["segment"], drafted["country"]) == (
        "retail_goods",
        "sole_prop",
        "US",
    )
    assert drafted["llm_provider"] == "offline"
    assert drafted["signal_codes"] == []
    decided = store.payload(CASE, "case.decided")
    assert decided["tier"] == "T1_AUTO_APPROVE"
    assert decided["bundle_hash"] == case.bundle_hash
    completed = {p["check"]: p["status"] for c, t, p in store.events if t == "check.completed"}
    assert completed == {
        "identity": "pass",
        "tax_id": "pass",
        "sanctions": "pass",
        "web_presence": "pass",
    }
    live = store.payload(CASE, "case.live")
    assert live["tier"] == "T1_AUTO_APPROVE"
    assert live["ttft_seconds"] == store.extra[CASE]["ttft_seconds"]

    [(_, decision)] = store.decisions
    assert decision.template_id == "decision.t1_approved"
    assert decision.inputs["profile"]["confirmed"] is True
    # Append-only decision records hold no identifying text (data-model.md, decisions.inputs).
    assert not {"business_name", "description", "web_url"} & set(decision.inputs["profile"])
    assert "industry_id" in decision.inputs["profile"]
    assert {a.action for a in store.audit} >= {
        "profile.drafted",
        "profile.confirmed",
        "case.decided",
        "case.live",
    }
    # The vault saw a token, never the business name, in the forward request.
    [(vendor, op, tokens, _)] = world.vault.forwards
    assert (vendor, op) == ("opensanctions", "screen")
    assert all(v.startswith("tok_") for v in tokens.values())
    # Agent copy is template-only.
    assert all(tid for role, _, tid in store.messages[CASE] if role == "agent")


async def test_injected_site_forces_review(world: Any) -> None:
    _start(world, "I make soy candles in Austin, it's just me. joscandles.com")
    _wire_vendors(world)
    outcome = await run_onboarding(CASE, world.rt, world.steps(), world.cfg)
    assert outcome == "in_review"
    drafted = world.store.payload(CASE, "profile.drafted")
    assert "prompt_injection_suspected" in drafted["signal_codes"]
    decided = world.store.payload(CASE, "case.decided")
    assert decided["tier"] == "T3_REVIEW"
    assert world.store.cases[CASE].status == "in_review"
    audit = next(a for a in world.store.audit if a.action == "profile.drafted")
    assert "web:joscandles.com" in audit.details["signal_sources"]
    assert {"ignore_previous", "approve_request"} <= set(audit.details["injection_patterns"])
    assert "payment.link_created" not in world.store.event_types(CASE)


async def test_hempwell_is_waitlisted(world: Any) -> None:
    _start(world, "Hempwell GmbH, team of 12, sells CBD oils from Berlin. hempwell.de")
    outcome = await run_onboarding(CASE, world.rt, world.steps(), world.cfg)
    assert outcome == "waitlisted"
    assert world.store.cases[CASE].status == "waitlisted"
    assert "case.waitlisted" in world.store.event_types(CASE)
    assert world.store.decisions == []


async def test_sanctions_vendor_error_fails_closed_to_review(world: Any) -> None:
    world.vault.fail_forward = True
    _start(world, J1_TEXT)
    _wire_vendors(world)
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "in_review"
    sanctions = world.store.checks[CASE]["sanctions"]
    assert (sanctions.status, sanctions.error_code) == ("error", "timeout")
    assert world.store.payload(CASE, "case.decided")["tier"] == "T3_REVIEW"


async def test_kyc_never_completed_fails_closed(world: Any) -> None:
    _start(world, J1_TEXT)
    _wire_vendors(world, kyc=False)
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "in_review"
    identity = world.store.checks[CASE]["identity"]
    assert (identity.status, identity.error_code) == ("error", "vendor_not_final")
    # Waited the full KYC timeout in bounded slices.
    waits = [t for topic, t in world.rt.recv_log if topic == TOPIC_KYC_UPDATED]
    assert sum(waits) == world.cfg.kyc_timeout_s


async def test_strong_sanctions_match_is_legal_decline(world: Any) -> None:
    _start(world, "Volkov Trading LLC sells candles and gifts in Austin, Texas. volkovtrading.com")
    _wire_vendors(world)
    outcome = await run_onboarding(CASE, world.rt, world.steps(), world.cfg)
    decided = world.store.payload(CASE, "case.decided")
    assert outcome == "declined"
    assert decided["tier"] == "DECLINE"
    assert decided["legal_prohibition"] is True


async def test_unhandled_step_error_parks_in_review(world: Any) -> None:
    world.store.fail_get_checks = True  # kyc_start raises -> workflow catches -> fail_closed
    _start(world, J1_TEXT)
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "in_review"
    assert "fail_closed" in world.rt.step_log
    [(_, decision)] = world.store.decisions
    assert (decision.tier, decision.reason_codes, decision.legal_prohibition) == (
        "T3_REVIEW",
        ("workflow_error",),
        False,
    )


async def test_payment_timeout_keeps_awaiting_payment(world: Any) -> None:
    _start(world, J1_TEXT)
    _wire_vendors(world, pay=False)
    assert (
        await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "awaiting_payment_timeout"
    )
    assert world.store.cases[CASE].status == "awaiting_payment"
    waits = [t for topic, t in world.rt.recv_log if topic == TOPIC_PAYMENT_COMPLETED]
    assert sum(waits) == world.cfg.payment_timeout_s


async def test_wrong_order_id_is_ignored(world: Any) -> None:
    _start(world, J1_TEXT)
    _wire_vendors(world)
    world.rt.send(
        TOPIC_PAYMENT_COMPLETED,
        {"provider": "mock", "order_id": "SOMEONEELSE", "vendor_event_id": "x"},
    )
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "live"


async def test_no_message_is_abandoned(world: Any) -> None:
    world.store.add_case(CASE)
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "abandoned"
    assert world.store.events == []


async def test_stale_confirmation_is_ignored_and_correction_redrafts(world: Any) -> None:
    world.store.add_case(CASE, "I sell things.")
    rt = world.rt
    rt.send(TOPIC_MERCHANT_MESSAGE, MSG)
    rt.send(TOPIC_MERCHANT_CONFIRMED, {"profile_revision": 7})  # stale: ignored
    world.store.messages[CASE].append(("merchant", J1_TEXT, None))
    rt.send(TOPIC_MERCHANT_MESSAGE, {"message_id": "msg_01937a3e-0000-7000-8000-0000000000ab"})
    _wire_vendors(world)
    # The api only accepts a confirm for the current draft revision, so it arrives after revision 2.
    rt.hooks[TOPIC_MERCHANT_CONFIRMED] = lambda: (
        {"profile_revision": 2} if world.store.cases[CASE].profile_revision == 2 else None
    )
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "live"
    drafted = [p for c, t, p in world.store.events if t == "profile.drafted"]
    assert [d["profile_revision"] for d in drafted] == [1, 2]
    assert drafted[1]["industry_id"] == "retail_goods"
    assert world.store.cases[CASE].profile_confirmed_revision == 2


async def test_malformed_signals_are_ignored(world: Any) -> None:
    world.store.add_case(CASE, J1_TEXT)
    world.rt.send(TOPIC_MERCHANT_MESSAGE, {"text": "inject me"})  # wrong shape: ignored
    world.rt.send(TOPIC_MERCHANT_MESSAGE, MSG)
    world.rt.send(TOPIC_MERCHANT_CONFIRMED, {"profile_revision": "one"})
    world.rt.send(TOPIC_MERCHANT_CONFIRMED, {"profile_revision": 1})
    _wire_vendors(world)
    assert await run_onboarding(CASE, world.rt, world.steps(), world.cfg) == "live"


# ------------------------------------------------------------------ idempotent re-execution
async def test_steps_are_idempotent_when_re_executed(world: Any) -> None:
    """DBOS re-runs a step whose checkpoint was lost (crash after commit). Guards make it a
    no-op."""
    store = world.store
    store.add_case(CASE, J1_TEXT)
    steps = world.steps()
    out = await steps.intake(CASE)
    assert out.applied
    assert out.revision == 1

    pin1 = await steps.confirm_and_pin(CASE, 1, ())
    n_events = len(store.events)
    pin2 = await steps.confirm_and_pin(CASE, 1, ())
    # A replay after a committed pin reports the same outcome (so the workflow carries on) and
    # writes nothing new.
    assert (pin1.kind, pin2.kind) == ("pinned", "pinned")
    assert pin2.required_checks == pin1.required_checks
    assert len(store.events) == n_events

    start1 = await steps.kyc_start(CASE)
    start2 = await steps.kyc_start(CASE)
    assert start1.inquiry_id == start2.inquiry_id
    assert store.event_types(CASE).count("check.action_required") == 1
    world.kyc.complete(start1.inquiry_id, "approved")
    kyc = await steps.kyc_collect(CASE, start1.inquiry_id, None, ("identity", "tax_id"))
    await steps.kyc_collect(CASE, start1.inquiry_id, None, ("identity", "tax_id"))
    assert store.event_types(CASE).count("check.completed") == 2

    s = await steps.sanctions(CASE)
    w = await steps.web_presence(CASE)
    results = (*kyc.results, *s.results, *w.results)
    d1 = await steps.decide(CASE, results, ())
    d2 = await steps.decide(CASE, results, ())
    assert len(store.decisions) == 1
    assert (d1.tier, d2.tier) == ("T1_AUTO_APPROVE", "T1_AUTO_APPROVE")

    o1 = await steps.recommend_and_order(CASE)
    o2 = await steps.recommend_and_order(CASE)
    assert o1.order_id == o2.order_id
    assert len(store.payments[CASE]) == 1

    assert o1.order_id is not None
    wrong_amount = await steps.mark_live(CASE, o1.order_id, d1.tier, 1, "USD")
    wrong_currency = await steps.mark_live(CASE, o1.order_id, d1.tier, 100, "CAD")
    no_amount = await steps.mark_live(CASE, o1.order_id, d1.tier, None, "USD")
    no_currency = await steps.mark_live(CASE, o1.order_id, d1.tier, 100, None)
    neither = await steps.mark_live(CASE, o1.order_id, d1.tier)
    assert (wrong_amount.applied, wrong_currency.applied) == (False, False)
    assert (no_amount.applied, no_currency.applied, neither.applied) == (False, False, False)
    assert "case.live" not in store.event_types(CASE)
    l1 = await steps.mark_live(CASE, o1.order_id, d1.tier, 100, "USD")
    l2 = await steps.mark_live(CASE, o1.order_id, d1.tier)
    assert (l1.applied, l2.applied) == (True, False)
    assert store.event_types(CASE).count("case.live") == 1


async def test_pinned_bundle_unavailable_fails_closed(world: Any) -> None:
    store = world.store
    store.add_case(CASE, J1_TEXT)
    steps = world.steps()
    await steps.intake(CASE)
    await steps.confirm_and_pin(CASE, 1, ())
    from dataclasses import replace

    store.cases[CASE] = replace(store.cases[CASE], bundle_hash="f" * 64)
    out = await steps.decide(CASE, (), ())
    assert out.tier == "T3_REVIEW"
    assert "policy_version_mismatch" in store.payload(CASE, "case.decided")["reason_codes"]


async def test_every_event_payload_is_pii_free(world: Any) -> None:
    _start(world, J1_TEXT + " Contact maya@example.com")
    _wire_vendors(world)
    await run_onboarding(CASE, world.rt, world.steps(), world.cfg)
    blob = repr(world.store.events) + repr(world.store.audit)
    for needle in ("maya@example.com", "Maya's Slow Burn", "soy candles", "farmers market"):
        assert needle not in blob


async def test_confirm_pins_when_api_already_moved_case_to_verifying(world: Any) -> None:
    """The api applies the merchant's edits and sets `verifying` before it sends
    `merchant.confirmed` (coordination.md, Core/API). Found by the local full-stack J1 run: the
    old guard only accepted `awaiting_confirmation` and ended every real workflow as stale."""
    from dataclasses import replace

    store = world.store
    store.add_case(CASE, J1_TEXT)
    steps = world.steps()
    assert (await steps.intake(CASE)).applied
    store.cases[CASE] = replace(store.cases[CASE], status="verifying")

    pin = await steps.confirm_and_pin(CASE, 1, ("industry_id",))
    assert pin.kind == "pinned"
    assert store.cases[CASE].bundle_hash is not None
    assert "profile.confirmed" in store.event_types(CASE)
    # A confirmation for a revision that is not the pinned one is still refused.
    assert (await steps.confirm_and_pin(CASE, 2, ())).kind == "stale"
