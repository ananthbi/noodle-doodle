"""``onboarding_workflow(case_id)``: the per-case durable workflow (backlog brief,
"onboardkit_worker").

1. intake (fetch -> scan -> draft) for each merchant message
2. emit ``profile.drafted`` (inside the intake step's transaction)
3. ``recv(merchant.confirmed)``
4. compose + pin the bundle hash on the case
5. checks as steps: kyc via hosted inquiry (identity + tax_id), sanctions via ``vault.forward``,
   web_presence via the fetcher, KYB (CA: hosted Persona KYB inquiry; US: Middesk via the vault),
   pack ``web_policy_scan`` checks (refund_policy) via the fetcher; others -> needs_document
6. ``decide`` -> persist Decision + audit
7. T1/T2: rank integrations, create the test order, ``recv(payment.completed)`` (timeout) -> LIVE
+ TTFT
8. T3: open the review item (+ advisory summary), ``recv(review.decided)``: approve -> 7 (T2),
   decline -> 9
9. DECLINE (automated or analyst): open the appeal once, ``recv(appeal.decided)``: overturned ->
   7 (T2), upheld -> declined

This module is deterministic orchestration only: every side effect is a ``Runtime.step`` and every
wait a ``Runtime.recv``, so DBOS can replay it. It never reads the clock; waits are bounded by
summed timeouts.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from onboardkit_core.constants import (
    TOPIC_APPEAL_DECIDED,
    TOPIC_KYC_UPDATED,
    TOPIC_MERCHANT_CONFIRMED,
    TOPIC_MERCHANT_MESSAGE,
    TOPIC_PAYMENT_COMPLETED,
    TOPIC_REVIEW_DECIDED,
)
from onboardkit_policy import CheckResult
from onboardkit_worker.config import WorkerConfig
from onboardkit_worker.review_steps import CheckPlan, Resumed
from onboardkit_worker.runtime import Runtime, StepPolicy
from onboardkit_worker.signals import (
    AppealDecided,
    KycUpdated,
    MerchantConfirmed,
    MerchantMessage,
    PaymentCompleted,
    ReviewDecided,
    parse,
)
from onboardkit_worker.steps import KYC_CHECKS, SIGNAL_INJECTION, OnboardingSteps, SignalPair

Outcome = Literal[
    "live",
    "awaiting_payment_timeout",
    "payment_link_failed",
    "in_review",
    "declined",
    "waitlisted",
    "abandoned",
    "stale_confirmation",
]


@dataclass(frozen=True, slots=True)
class Policies:
    db: StepPolicy
    intake: StepPolicy
    vendor: StepPolicy

    @classmethod
    def from_config(cls, cfg: WorkerConfig) -> Policies:
        return cls(
            db=StepPolicy(timeout_s=cfg.db_step_timeout_s),
            intake=StepPolicy(timeout_s=cfg.intake_step_timeout_s, max_attempts=2),
            vendor=StepPolicy(timeout_s=cfg.vendor_step_timeout_s * 2 + 5),
        )


class _AbandonedError(Exception):
    pass


async def _intake_phase(
    case_id: str, rt: Runtime, steps: OnboardingSteps, cfg: WorkerConfig, p: Policies
) -> tuple[int, tuple[str, ...], list[SignalPair]]:
    """Drafts on each merchant message until the merchant confirms the current revision.

    DBOS ``recv`` waits on one topic, so after the first draft we alternate a bounded wait for
    ``merchant.confirmed`` with a non-blocking check for new messages (back-off 2 s -> 5 min).
    """
    revision = 0
    sticky: list[
        SignalPair
    ] = []  # injection signals stay on the case once seen (prototype behaviour)
    latest: list[SignalPair] = []
    waited = 0.0
    poll = cfg.confirm_poll_initial_s

    async def run_intake() -> None:
        nonlocal revision, latest
        try:
            out = await rt.step("intake", p.intake, steps.intake, case_id)
        except Exception:
            return
        if out.applied:
            revision = out.revision
        latest = [s for s in out.signals if s[0] != SIGNAL_INJECTION]
        sticky.extend(s for s in out.signals if s[0] == SIGNAL_INJECTION and s not in sticky)

    while True:
        if revision == 0:
            raw = await rt.recv(TOPIC_MERCHANT_MESSAGE, cfg.intake_idle_timeout_s)
            if parse(MerchantMessage, raw) is None:
                if raw is None:
                    raise _AbandonedError
                continue
            await run_intake()
            continue

        conf = parse(MerchantConfirmed, await rt.recv(TOPIC_MERCHANT_CONFIRMED, poll))
        if conf is not None and conf.profile_revision == revision:
            return revision, conf.edited_fields, [*sticky, *latest]
        # A stale confirmation (the api already answered 409) falls through and is dropped.
        if parse(MerchantMessage, await rt.recv(TOPIC_MERCHANT_MESSAGE, 0)) is not None:
            await run_intake()
            poll, waited = cfg.confirm_poll_initial_s, 0.0
            continue
        if conf is not None:
            continue
        waited += poll
        if waited >= cfg.intake_idle_timeout_s:
            raise _AbandonedError
        poll = min(poll * 2, cfg.confirm_poll_max_s)


async def _wait_inquiry(rt: Runtime, inquiry_id: str, timeout_s: float) -> None:
    """Wait for the hosted-inquiry webhook (bounded slices; other inquiries' updates are
    dropped, so hosted flows run one at a time)."""
    remaining = timeout_s
    while remaining > 0:
        slice_s = min(remaining, 3600.0)
        upd = parse(KycUpdated, await rt.recv(TOPIC_KYC_UPDATED, slice_s))
        if upd is None:
            remaining -= slice_s
            continue
        if upd.inquiry_id == inquiry_id and upd.is_terminal:
            return


async def _kyb(
    case_id: str,
    plan: CheckPlan,
    rt: Runtime,
    steps: OnboardingSteps,
    cfg: WorkerConfig,
    p: Policies,
) -> list[CheckResult]:
    results: list[CheckResult] = []
    if plan.hosted_kyb:
        start = await rt.step("kyb_hosted_start", p.vendor, steps.kyb_hosted_start, case_id)
        if start.ref is not None:
            await _wait_inquiry(rt, start.ref, cfg.kyc_timeout_s)
        results += await rt.step(
            "kyb_hosted_collect",
            p.vendor,
            steps.kyb_hosted_collect,
            case_id,
            start.ref,
            start.error_code,
            plan.hosted_kyb,
        )
    if plan.middesk_kyb:
        biz = await rt.step("kyb_middesk_start", p.vendor, steps.kyb_middesk_start, case_id)
        for attempt in range(cfg.kyb_poll_attempts):
            final = biz.ref is None or attempt == cfg.kyb_poll_attempts - 1
            got = await rt.step(
                f"kyb_middesk_poll.{attempt}",
                p.vendor,
                steps.kyb_middesk_poll,
                case_id,
                biz.ref,
                biz.error_code,
                final,
            )
            if got is not None:
                results += got
                break
            await rt.recv("kyb.poll", cfg.kyb_poll_interval_s)  # durable sleep
    return results


async def _kyc(
    case_id: str,
    wanted: tuple[str, ...],
    rt: Runtime,
    steps: OnboardingSteps,
    cfg: WorkerConfig,
    p: Policies,
) -> list[CheckResult]:
    start = await rt.step("kyc_start", p.vendor, steps.kyc_start, case_id)
    if start.inquiry_id is not None:
        remaining = cfg.kyc_timeout_s
        while remaining > 0:
            # Bounded slices keep the wait deterministic without reading the clock.
            slice_s = min(remaining, 3600.0)
            upd = parse(KycUpdated, await rt.recv(TOPIC_KYC_UPDATED, slice_s))
            if upd is None:
                remaining -= slice_s
                continue
            if upd.inquiry_id == start.inquiry_id and upd.is_terminal:
                break
    out = await rt.step(
        "kyc_collect",
        p.vendor,
        steps.kyc_collect,
        case_id,
        start.inquiry_id,
        start.error_code,
        wanted,
    )
    return list(out.results)


async def run_onboarding(
    case_id: str, rt: Runtime, steps: OnboardingSteps, cfg: WorkerConfig
) -> Outcome:
    p = Policies.from_config(cfg)
    try:
        revision, edited, signals = await _intake_phase(case_id, rt, steps, cfg, p)
    except _AbandonedError:
        return "abandoned"

    pin = await rt.step("confirm_and_pin", p.db, steps.confirm_and_pin, case_id, revision, edited)
    if pin.kind == "waitlisted":
        return "waitlisted"
    if pin.kind == "stale":
        return "stale_confirmation"

    try:
        results: list[CheckResult] = []
        plan = await rt.step("plan_checks", p.db, steps.plan_checks, case_id)
        kyc_wanted = tuple(c for c in pin.required_checks if c in KYC_CHECKS)
        if kyc_wanted:
            results += await _kyc(case_id, kyc_wanted, rt, steps, cfg, p)
        results += await _kyb(case_id, plan, rt, steps, cfg, p)
        handled = {*KYC_CHECKS, *plan.hosted_kyb, *plan.middesk_kyb}
        for check in pin.required_checks:
            if check in handled:
                continue
            if check == "sanctions":
                out = await rt.step("check.sanctions", p.vendor, steps.sanctions, case_id)
            elif check == "web_presence":
                out = await rt.step("check.web_presence", p.vendor, steps.web_presence, case_id)
            elif check in plan.web_policy:
                scanned = await rt.step(
                    f"check.{check}", p.vendor, steps.web_policy_check, case_id, check
                )
                results += scanned
                continue
            else:
                out = await rt.step(f"check.{check}", p.db, steps.manual_check, case_id, check)
            results += out.results
            signals += [s for s in out.signals if s not in signals]

        decision = await rt.step(
            "decide", p.db, steps.decide, case_id, tuple(results), tuple(signals)
        )
    except Exception:
        decision = await rt.step("fail_closed", p.db, steps.fail_closed, case_id, "workflow_error")

    tier, decision_id = decision.tier, decision.decision_id
    if tier == "T3_REVIEW":
        verdict = await _review(case_id, tuple(signals), rt, steps, cfg, p)
        if verdict is None:
            return "in_review"
        tier, decision_id = verdict.tier, verdict.decision_id
    if tier == "DECLINE":
        overturned = await _appeal(case_id, decision_id, rt, steps, cfg, p)
        if overturned is None:
            return "declined"
        tier = overturned.tier
    return await _pay(case_id, tier, rt, steps, cfg, p)


async def _review(
    case_id: str,
    signals: tuple[tuple[str, str], ...],
    rt: Runtime,
    steps: OnboardingSteps,
    cfg: WorkerConfig,
    p: Policies,
) -> Resumed | None:
    """Open the work item and wait for the analyst decision (written by the api)."""
    opened = await rt.step("open_review", p.db, steps.open_review, case_id, signals)
    if opened.review_item_id is None:
        return None
    await rt.step("review_summary", p.intake, steps.review_summary, case_id, opened.review_item_id)
    remaining = cfg.review_timeout_s
    while remaining > 0:
        slice_s = min(remaining, 24 * 3600.0)
        got = parse(ReviewDecided, await rt.recv(TOPIC_REVIEW_DECIDED, slice_s))
        if got is None:
            remaining -= slice_s
            continue
        if got.review_item_id != opened.review_item_id:
            continue
        resumed = await rt.step(
            "resume_after_review",
            p.db,
            steps.resume_after_decision,
            case_id,
            got.decision_id,
            "review",
        )
        if resumed is not None:
            return resumed
    return None


async def _appeal(
    case_id: str,
    declined_decision_id: str,
    rt: Runtime,
    steps: OnboardingSteps,
    cfg: WorkerConfig,
    p: Policies,
) -> Resumed | None:
    """Open the appeal (once per case) and wait for a senior analyst; an overturn resumes to
    the payment link, anything else ends declined."""
    opened = await rt.step("open_appeal", p.db, steps.open_appeal, case_id, declined_decision_id)
    if opened.review_item_id is None or opened.appeal_id is None:
        return None
    await rt.step("appeal_summary", p.intake, steps.review_summary, case_id, opened.review_item_id)
    remaining = cfg.appeal_timeout_s
    while remaining > 0:
        slice_s = min(remaining, 24 * 3600.0)
        got = parse(AppealDecided, await rt.recv(TOPIC_APPEAL_DECIDED, slice_s))
        if got is None:
            remaining -= slice_s
            continue
        if got.appeal_id != opened.appeal_id:
            continue
        resumed = await rt.step(
            "resume_after_appeal",
            p.db,
            steps.resume_after_decision,
            case_id,
            got.decision_id,
            "appeal",
        )
        if resumed is None:
            continue
        return resumed if resumed.tier == "T2_CONDITIONAL" else None
    return None


async def _pay(
    case_id: str, tier: str, rt: Runtime, steps: OnboardingSteps, cfg: WorkerConfig, p: Policies
) -> Outcome:
    order = await rt.step("recommend_and_order", p.vendor, steps.recommend_and_order, case_id)
    if order.order_id is None:
        return "payment_link_failed"
    remaining = cfg.payment_timeout_s
    while remaining > 0:
        slice_s = min(remaining, 6 * 3600.0)
        paid = parse(PaymentCompleted, await rt.recv(TOPIC_PAYMENT_COMPLETED, slice_s))
        if paid is None:
            remaining -= slice_s
            continue
        if paid.order_id != order.order_id:
            continue  # not this case's order: ignore and keep waiting
        live = await rt.step(
            "mark_live",
            p.db,
            steps.mark_live,
            case_id,
            paid.order_id,
            tier,
            paid.amount_minor,
            paid.currency,
        )
        if live.applied:
            return "live"
    return "awaiting_payment_timeout"
