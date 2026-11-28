"""``onboarding_workflow(case_id)``: the per-case durable workflow (backlog brief,
"onboardkit_worker").

1. intake (fetch -> scan -> draft) for each merchant message
2. emit ``profile.drafted`` (inside the intake step's transaction)
3. ``recv(merchant.confirmed)``
4. compose + pin the bundle hash on the case
5. checks as steps: kyc via hosted inquiry (identity + tax_id), sanctions via ``vault.forward``,
   web_presence via the fetcher; checks without an executor -> needs_document
6. ``decide`` -> persist Decision + audit
7. T1/T2: rank integrations, create the test order, ``recv(payment.completed)`` (timeout) -> LIVE
+ TTFT
8. T3: parked in review (analyst flow is M2)

This module is deterministic orchestration only: every side effect is a ``Runtime.step`` and every
wait a ``Runtime.recv``, so DBOS can replay it. It never reads the clock; waits are bounded by
summed timeouts.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from onboardkit_core.constants import (
    TOPIC_KYC_UPDATED,
    TOPIC_MERCHANT_CONFIRMED,
    TOPIC_MERCHANT_MESSAGE,
    TOPIC_PAYMENT_COMPLETED,
)
from onboardkit_policy import CheckResult
from onboardkit_worker.config import WorkerConfig
from onboardkit_worker.runtime import Runtime, StepPolicy
from onboardkit_worker.signals import (
    KycUpdated,
    MerchantConfirmed,
    MerchantMessage,
    PaymentCompleted,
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
        kyc_wanted = tuple(c for c in pin.required_checks if c in KYC_CHECKS)
        if kyc_wanted:
            results += await _kyc(case_id, kyc_wanted, rt, steps, cfg, p)
        for check in pin.required_checks:
            if check in KYC_CHECKS:
                continue
            if check == "sanctions":
                out = await rt.step("check.sanctions", p.vendor, steps.sanctions, case_id)
            elif check == "web_presence":
                out = await rt.step("check.web_presence", p.vendor, steps.web_presence, case_id)
            else:
                out = await rt.step(f"check.{check}", p.db, steps.manual_check, case_id, check)
            results += out.results
            signals += [s for s in out.signals if s not in signals]

        decision = await rt.step(
            "decide", p.db, steps.decide, case_id, tuple(results), tuple(signals)
        )
    except Exception:
        await rt.step("fail_closed", p.db, steps.fail_closed, case_id, "workflow_error")
        return "in_review"

    if decision.tier == "T3_REVIEW":
        return "in_review"  # M2: wait for the analyst decision here
    if decision.tier == "DECLINE":
        return "declined"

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
            decision.tier,
            paid.amount_minor,
            paid.currency,
        )
        if live.applied:
            return "live"
    return "awaiting_payment_timeout"
