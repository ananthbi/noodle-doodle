"""M2 workflow steps: check executors (KYB, web_policy_scan), the human review queue and appeals.

Same rules as ``steps.py``: inputs and outputs are ids, codes and numbers only (DBOS checkpoints
them); every state change is one guarded ``CaseStore.apply``; failures fail closed (a check error
is ``status=error`` -> T3; nothing here approves or declines on its own). Analyst decisions are
written by the api; the worker only validates and resumes from them (ADR-0001).
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

import structlog
from opentelemetry import metrics, trace

from onboardkit_policy import (
    Bundle,
    CheckResult,
    EffectivePolicy,
    PolicyError,
    compose,
    make_bundle,
)
from onboardkit_worker.ports import (
    AgentMessage,
    AppealInsert,
    AuditSpec,
    BundleSource,
    CaseRow,
    CaseStore,
    CheckNotTerminal,
    CheckUpsert,
    DecisionRow,
    EventSpec,
    Mutation,
    NoAppealOnCase,
    NoOpenReviewItem,
    ReviewItemInsert,
    SignalInsert,
    StatusIn,
    SummaryInsert,
)

if TYPE_CHECKING:
    from onboardkit_worker.steps import Deps

_log = structlog.get_logger("onboardkit_worker.review")
_tracer = trace.get_tracer("onboardkit_worker")
_meter = metrics.get_meter("onboardkit_worker")
_queued = _meter.create_counter("onboardkit.review.items_opened", unit="{item}")
_summaries = _meter.create_counter("onboardkit.review.summaries", unit="{summary}")

SIGNAL_INJECTION = "prompt_injection_suspected"
#: Checks a hosted Persona KYB inquiry answers (CA corporations: registry, BN, UBO capture).
HOSTED_KYB_CHECKS = ("business_registration", "business_number", "beneficial_owners")
#: Checks Middesk answers (US): the registration (and its NAICS classification).
MIDDESK_KYB_CHECKS = ("business_registration",)
_SOURCE_KIND = Literal["website", "merchant_message", "check", "policy", "system"]


# ------------------------------------------------------------------ step outputs (checkpointed)
@dataclass(frozen=True, slots=True)
class CheckPlan:
    """Which executor runs each pinned check (derived from the pinned bundle, never the clock)."""

    hosted_kyb: tuple[str, ...] = ()
    middesk_kyb: tuple[str, ...] = ()
    web_policy: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class VendorRef:
    ref: str | None
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class ReviewOpened:
    review_item_id: str | None
    kind: Literal["review", "appeal"] = "review"
    appeal_id: str | None = None


@dataclass(frozen=True, slots=True)
class Resumed:
    """The analyst decision the workflow resumes from (validated against the store)."""

    decision_id: str
    tier: str


def add_business_days(start: datetime, days: int) -> datetime:
    """``start`` plus ``days`` business days (Mon-Fri; public holidays are not modelled)."""
    out, left = start, days
    while left > 0:
        out += timedelta(days=1)
        if out.weekday() < 5:
            left -= 1
    return out


async def load_pinned_bundle(
    bundles: BundleSource, store: CaseStore, tenant_id: str, bundle_hash: str | None
) -> Bundle | None:
    """A pinned bundle: the in-process cache, else ``policy_bundles`` (hash-checked). None when
    neither has it."""
    if bundle_hash is None:
        return None
    cached = bundles.by_hash(tenant_id, bundle_hash)
    if cached is not None:
        return cached
    text = await store.get_policy_bundle(tenant_id, bundle_hash)
    if text is None:
        return None
    try:
        bundle = make_bundle(json.loads(text), tenant_id=tenant_id)
    except (ValueError, PolicyError):
        return None
    return bundle if bundle.hash == bundle_hash else None


def _source_kind(source: str) -> tuple[_SOURCE_KIND, str | None]:
    """Map an agent/worker signal source code onto ``case_signals.source_kind`` (+ ref)."""
    if source == "merchant_message":
        return "merchant_message", None
    if source.startswith("web:"):
        return "website", source[:128]
    if source.startswith("check."):
        return "check", source.removeprefix("check.")[:128]
    return "system", None


class ReviewSteps:
    """Mixed into ``OnboardingSteps``; relies on its ``d``, ``tenant_id`` and helpers."""

    if TYPE_CHECKING:
        d: Deps
        tenant_id: str

        async def _persist_results(
            self,
            case: CaseRow,
            results: list[CheckResult],
            ms: int,
            refs: dict[str, str] | None = None,
        ) -> None: ...

        def _msg(self, template_id: str, body: str | None = None) -> AgentMessage: ...

        @staticmethod
        def _msg_event(m: AgentMessage) -> EventSpec: ...

    # ------------------------------------------------------------ pinned bundle
    async def pinned_bundle(self, case: CaseRow) -> Bundle | None:
        """The case's pinned bundle (see ``load_pinned_bundle``); callers fail closed on None."""
        return await load_pinned_bundle(
            self.d.bundles, self.d.store, case.tenant_id, case.bundle_hash
        )

    async def _effective(self, case: CaseRow, bundle: Bundle) -> EffectivePolicy | None:
        from onboardkit_worker.steps import _draft

        eff = compose(bundle, _draft(case).to_merchant_profile(confirmed=True))
        return eff if isinstance(eff, EffectivePolicy) else None

    # ------------------------------------------------------------ check plan
    async def plan_checks(self, case_id: str) -> CheckPlan:
        case = await self.d.store.get_case(self.tenant_id, case_id)
        bundle = await self.pinned_bundle(case)
        if bundle is None:
            return CheckPlan()
        eff = await self._effective(case, bundle)
        if eff is None:
            return CheckPlan()
        wanted = set(case.required_checks)
        hosted = tuple(c for c in HOSTED_KYB_CHECKS if c in wanted)
        middesk = tuple(c for c in MIDDESK_KYB_CHECKS if c in wanted)
        scans = tuple(
            c
            for c in case.required_checks
            if (t := bundle.policy.check_types.get(c)) is not None and t.web_policy_scan
        )
        if eff.kyb_provider == "persona":
            return CheckPlan(hosted_kyb=hosted, web_policy=scans)
        return CheckPlan(middesk_kyb=middesk, web_policy=scans)

    # ------------------------------------------------------------ CA KYB: hosted Persona inquiry
    async def kyb_hosted_start(self, case_id: str) -> VendorRef:
        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        existing = (await d.store.get_checks(case.tenant_id, case_id)).get(HOSTED_KYB_CHECKS[0])
        if existing and existing.vendor_ref:
            return VendorRef(existing.vendor_ref)
        if d.kyb_hosted is None:
            return VendorRef(None, "vendor_unavailable")
        try:
            async with asyncio.timeout(d.cfg.vendor_step_timeout_s):
                inquiry = await d.kyb_hosted.create_business_inquiry(case_id, case.tenant_id)
        except Exception as exc:
            from onboardkit_worker.steps import _error_code

            return VendorRef(None, _error_code(exc))
        msg = self._msg("agent.business_action")
        await d.store.apply(
            Mutation(
                case.tenant_id,
                case_id,
                (StatusIn(frozenset({"verifying"})), CheckNotTerminal(HOSTED_KYB_CHECKS[0])),
                # Only one check row may hold the vendor ref (webhook routing is unique on it).
                checks=(
                    CheckUpsert(
                        check=HOSTED_KYB_CHECKS[0],
                        status="action_required",
                        provider="persona" if d.vendor_mode == "sandbox" else "mock",
                        vendor_mode=d.vendor_mode,
                        vendor_ref=inquiry.id,
                        action_url=inquiry.hosted_url,
                    ),
                ),
                agent_messages=(msg,),
                events=(
                    EventSpec("check.started", {"check": HOSTED_KYB_CHECKS[0]}),
                    EventSpec(
                        "check.action_required",
                        {"check": HOSTED_KYB_CHECKS[0], "action_url": inquiry.hosted_url},
                    ),
                    self._msg_event(msg),
                ),
            )
        )
        return VendorRef(inquiry.id)

    async def kyb_hosted_collect(
        self, case_id: str, inquiry_id: str | None, start_error: str | None, wanted: tuple[str, ...]
    ) -> tuple[CheckResult, ...]:
        from onboardkit_worker.steps import _check_error, _error_code

        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        started = time.monotonic()
        if inquiry_id is None or d.kyb_hosted is None:
            code = start_error or "vendor_unavailable"
            results = [_check_error(c, "persona", code) for c in wanted]
        else:
            try:
                async with asyncio.timeout(d.cfg.vendor_step_timeout_s):
                    got = {r.check: r for r in await d.kyb_hosted.get_business_checks(inquiry_id)}
            except Exception as exc:
                got = {c: _check_error(c, "persona", _error_code(exc)) for c in wanted}
            results = [got.get(c) or _check_error(c, "persona", "result_missing") for c in wanted]
        ms = int((time.monotonic() - started) * 1000)
        refs = {HOSTED_KYB_CHECKS[0]: inquiry_id} if inquiry_id else None
        await self._persist_results(case, results, ms, refs)
        return tuple(results)

    # ------------------------------------------------------------ US KYB: Middesk via the vault
    async def kyb_middesk_start(self, case_id: str) -> VendorRef:
        """Create the Middesk business through the vault forward: the worker sends a token, the
        vault reveals the legal name to Middesk only."""
        from onboardkit_worker.steps import _draft, _error_code

        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        existing = (await d.store.get_checks(case.tenant_id, case_id)).get("business_registration")
        if existing and existing.vendor_ref:
            return VendorRef(existing.vendor_ref)
        draft = _draft(case)
        if not draft.business_name:
            return VendorRef(None, "subject_missing")
        try:
            async with asyncio.timeout(d.cfg.vendor_step_timeout_s):
                token = await d.vault.tokenize(
                    case.tenant_id, case.merchant_id, "business_name", draft.business_name
                )
                resp = await d.vault.forward(
                    case.tenant_id,
                    vendor="middesk",
                    operation="verify",
                    tokens={"legal_name": token},
                    params={"external_id": case_id},
                )
            ref = resp.get("id")
            if not isinstance(ref, str):
                return VendorRef(None, "vendor_response_invalid")
        except Exception as exc:
            return VendorRef(None, _error_code(exc))
        await d.store.apply(
            Mutation(
                case.tenant_id,
                case_id,
                (StatusIn(frozenset({"verifying"})), CheckNotTerminal("business_registration")),
                checks=(
                    CheckUpsert(
                        check="business_registration",
                        status="pending",
                        provider="middesk" if d.vendor_mode == "sandbox" else "mock",
                        vendor_mode=d.vendor_mode,
                        vendor_ref=ref,
                    ),
                ),
                events=(EventSpec("check.started", {"check": "business_registration"}),),
            )
        )
        return VendorRef(ref)

    async def kyb_middesk_poll(
        self, case_id: str, business_id: str | None, start_error: str | None, final: bool
    ) -> tuple[CheckResult, ...] | None:
        """The registration result, or None while Middesk is still working (unless ``final``,
        which records ``vendor_not_final``). Never persists a non-terminal result."""
        from onboardkit_worker.steps import _check_error, _error_code

        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        started = time.monotonic()
        if business_id is None or d.kyb is None:
            result = _check_error(
                "business_registration", "middesk", start_error or "vendor_unavailable"
            )
        else:
            try:
                async with asyncio.timeout(d.cfg.vendor_step_timeout_s):
                    result = await d.kyb.get_result(business_id)
            except Exception as exc:
                code = _error_code(exc)
                if code == "vendor_not_final" and not final:
                    return None
                result = _check_error("business_registration", "middesk", code)
        await self._persist_results(case, [result], int((time.monotonic() - started) * 1000))
        return (result,)

    # ------------------------------------------------------------ web_policy_scan (J4)
    async def web_policy_check(self, case_id: str, check: str) -> tuple[CheckResult, ...]:
        from onboardkit_providers.web_policy import FetchedPage, assess_web_policy, candidate_urls
        from onboardkit_worker.steps import _check_error, _draft

        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        bundle = await self.pinned_bundle(case)
        ctype = bundle.policy.check_types.get(check) if bundle is not None else None
        scan = ctype.web_policy_scan if ctype is not None else None
        started = time.monotonic()
        url = _draft(case).web_url
        if scan is None:
            result = _check_error(check, "fetcher", "policy_unavailable")
        elif url is None:
            result = assess_web_policy(check, [], scan).model_copy(
                update={"status": scan.when_missing, "error_code": None, "reason_code": "no_url"}
            )
        else:
            pages: list[FetchedPage] = []
            for target in candidate_urls(url, scan):
                try:
                    async with asyncio.timeout(d.cfg.fetch_step_timeout_s):
                        res = await d.fetcher.fetch(target)
                    pages.append(FetchedPage(res.status, res.text, res.blocked_reason))
                except Exception:  # an unreachable path is just one missing page
                    pages.append(FetchedPage(None, "", "fetch_failed"))
            result = assess_web_policy(check, pages, scan)
        await self._persist_results(case, [result], int((time.monotonic() - started) * 1000))
        return (result,)

    # ------------------------------------------------------------ human review queue
    async def open_review(
        self, case_id: str, signal_pairs: tuple[tuple[str, str], ...]
    ) -> ReviewOpened:
        """Open the T3 work item for the case's latest decision (idempotent), persisting the
        decision's signals with their sources for the evidence pack."""
        d = self.d
        with _tracer.start_as_current_span("worker.open_review", attributes={"case.id": case_id}):
            case = await d.store.get_case(self.tenant_id, case_id)
            existing = await d.store.get_open_review_item(case.tenant_id, case_id)
            if existing is not None:
                return ReviewOpened(existing.id, existing.kind, existing.appeal_id)
            decision = await d.store.latest_decision(case.tenant_id, case_id)
            if decision is None or decision.tier != "T3_REVIEW" or case.status != "in_review":
                _log.warning("review.not_opened", case_id=case_id, reason="no_t3_decision")
                return ReviewOpened(None)
            bundle = await self.pinned_bundle(case)
            facts = await self._queue_facts(case, decision, bundle)
            if bundle is None or facts is None:
                _log.warning("review.not_opened", case_id=case_id, reason="pinned_bundle_missing")
                return ReviewOpened(None)
            now = d.clock.now()
            stored = await d.store.signal_codes(case.tenant_id, case_id)
            codes = {c for c, _ in signal_pairs} | stored
            item = ReviewItemInsert(
                id=d.ids.new("rvw"),
                kind="review",
                opened_decision_id=decision.id,
                reason_codes=decision.reason_codes,
                has_injection_signal=SIGNAL_INJECTION in codes,
                opened_at=now,
                due_at=now + timedelta(hours=bundle.policy.review_sla_hours),
                **facts,
            )
            applied = await d.store.apply(
                Mutation(
                    case.tenant_id,
                    case_id,
                    (StatusIn(frozenset({"in_review"})), NoOpenReviewItem()),
                    # Codes intake already stored with their source (URL, excerpt) are kept.
                    signals=tuple(self._signal_rows(signal_pairs, stored)),
                    review_item=item,
                    events=(self._queued_event(case, item, decision),),
                    audit=(
                        AuditSpec(
                            "review.queued",
                            "review_item",
                            item.id,
                            {"kind": "review", "decision_id": decision.id},
                            case.bundle_hash,
                        ),
                    ),
                )
            )
            if not applied:
                found = await d.store.get_open_review_item(case.tenant_id, case_id)
                return ReviewOpened(found.id if found else None)
            _queued.add(1, {"kind": "review"})
            return ReviewOpened(item.id)

    async def _queue_facts(
        self, case: CaseRow, decision: DecisionRow, bundle: Bundle | None
    ) -> dict[str, str] | None:
        """Categorical filter columns from the decision's effective policy (else recomposed)."""
        raw = decision.inputs.get("effective_policy")
        eff: EffectivePolicy | None = None
        if isinstance(raw, dict):
            try:
                eff = EffectivePolicy.model_validate(raw)
            except ValueError:
                eff = None
        if eff is None and bundle is not None:
            eff = await self._effective(case, bundle)
        if eff is None:
            return None
        return {
            "industry_id": eff.industry_id,
            "region_id": eff.region_id,
            "country": eff.country,
            "segment": eff.segment.value,
        }

    def _signal_rows(
        self, pairs: tuple[tuple[str, str], ...], stored: frozenset[str]
    ) -> list[SignalInsert]:
        rows: list[SignalInsert] = []
        for code, source in dict.fromkeys(pairs):
            if code in stored:
                continue
            kind, ref = _source_kind(source)
            rows.append(
                SignalInsert(
                    id=self.d.ids.new("sig"),
                    code=code,
                    source_kind=kind,
                    source_ref=ref,
                    detector=f"workflow.{kind}",
                )
            )
        return rows

    @staticmethod
    def _queued_event(case: CaseRow, item: ReviewItemInsert, decision: DecisionRow) -> EventSpec:
        from onboardkit_worker.steps import _rfc3339

        return EventSpec(
            "review.queued",
            {
                "case_id": case.id,
                "review_item_id": item.id,
                "kind": item.kind,
                "opened_decision_id": decision.id,
                "appeal_id": item.appeal_id,
                "opened_at": _rfc3339(item.opened_at),
                "due_at": _rfc3339(item.due_at),
                "bundle_hash": decision.bundle_hash,
            },
        )

    async def review_summary(self, case_id: str, review_item_id: str) -> bool:
        """Best effort: an advisory summary through the ``ReviewerSummarizer`` port. Never blocks
        or changes the review (ADR-0001: advisory only)."""
        d = self.d
        with _tracer.start_as_current_span(
            "worker.review_summary", attributes={"case.id": case_id}
        ):
            try:
                async with asyncio.timeout(d.cfg.intake_step_timeout_s):
                    draft = await d.summarizer.summarize(self.tenant_id, case_id, review_item_id)
            except Exception as exc:
                from onboardkit_worker.steps import _error_code

                _log.warning("review.summary_failed", case_id=case_id, error=_error_code(exc))
                _summaries.add(1, {"outcome": "error"})
                return False
            if draft is None:
                _summaries.add(1, {"outcome": "none"})
                return False
            applied = await d.store.apply(
                Mutation(
                    self.tenant_id,
                    case_id,
                    summary=SummaryInsert(d.ids.new("rsm"), review_item_id, draft),
                )
            )
            _summaries.add(1, {"outcome": "stored" if applied else "skipped"})
            return applied

    async def resume_after_decision(
        self, case_id: str, decision_id: str, expected: Literal["review", "appeal"]
    ) -> Resumed | None:
        """Validate the analyst decision the api signalled: it must exist on this case, be an
        analyst decision and match the case status the api set. Anything else is ignored."""
        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        decision = await d.store.get_decision(case.tenant_id, case_id, decision_id)
        if decision is None or decision.decided_by_kind != "analyst":
            _log.warning("review.signal_ignored", case_id=case_id, expected=expected)
            return None
        status_for_tier = {"T2_CONDITIONAL": "awaiting_payment", "DECLINE": "declined"}
        if status_for_tier.get(decision.tier) != case.status:
            _log.warning("review.signal_ignored", case_id=case_id, expected=expected)
            return None
        return Resumed(decision.id, decision.tier)

    # ------------------------------------------------------------ appeals
    async def open_appeal(self, case_id: str, declined_decision_id: str) -> ReviewOpened:
        """Every decline (automated or analyst) is appealable once (Balaji 2026-11-30). Opens the
        appeal and its senior-analyst work item; SLA in business days from the pinned pack."""
        d = self.d
        with _tracer.start_as_current_span("worker.open_appeal", attributes={"case.id": case_id}):
            case = await d.store.get_case(self.tenant_id, case_id)
            existing = await d.store.get_appeal(case.tenant_id, case_id)
            if existing is not None:
                held = await d.store.get_open_review_item(case.tenant_id, case_id)
                if held is not None and held.appeal_id == existing.id:
                    return ReviewOpened(held.id, "appeal", existing.id)
                return ReviewOpened(None, "appeal", existing.id)  # already appealed once
            decision = await d.store.get_decision(case.tenant_id, case_id, declined_decision_id)
            bundle = await self.pinned_bundle(case)
            facts = None
            if decision is not None and bundle is not None:
                facts = await self._queue_facts(case, decision, bundle)
            if decision is None or decision.tier != "DECLINE" or bundle is None or facts is None:
                _log.warning("appeal.not_opened", case_id=case_id)
                return ReviewOpened(None, "appeal")
            now = d.clock.now()
            days = bundle.policy.appeal_sla_business_days
            appeal = AppealInsert(
                id=d.ids.new("apl"),
                appealed_decision_id=decision.id,
                sla_business_days=days,
                opened_at=now,
                due_at=add_business_days(now, days),
            )
            codes = await d.store.signal_codes(case.tenant_id, case_id)
            item = ReviewItemInsert(
                id=d.ids.new("rvw"),
                kind="appeal",
                opened_decision_id=decision.id,
                appeal_id=appeal.id,
                reason_codes=decision.reason_codes,
                has_injection_signal=SIGNAL_INJECTION in codes,
                opened_at=now,
                due_at=appeal.due_at,
                **facts,
            )
            from onboardkit_worker.steps import _rfc3339

            applied = await d.store.apply(
                Mutation(
                    case.tenant_id,
                    case_id,
                    (StatusIn(frozenset({"declined"})), NoAppealOnCase(), NoOpenReviewItem()),
                    appeal=appeal,
                    review_item=item,
                    events=(
                        EventSpec(
                            "appeal.opened",
                            {
                                "case_id": case_id,
                                "appeal_id": appeal.id,
                                "review_item_id": item.id,
                                "appealed_decision_id": decision.id,
                                "sla_business_days": days,
                                "due_at": _rfc3339(appeal.due_at),
                            },
                        ),
                        self._queued_event(case, item, decision),
                    ),
                    audit=(
                        AuditSpec(
                            "appeal.opened",
                            "appeal",
                            appeal.id,
                            {"decision_id": decision.id, "sla_business_days": days},
                            case.bundle_hash,
                        ),
                    ),
                )
            )
            if not applied:  # a concurrent run won, or the case is no longer declined
                won = await d.store.get_appeal(case.tenant_id, case_id)
                found = await d.store.get_open_review_item(case.tenant_id, case_id)
                if won is not None and found is not None and found.appeal_id == won.id:
                    return ReviewOpened(found.id, "appeal", won.id)
                return ReviewOpened(None, "appeal", won.id if won else None)
            _queued.add(1, {"kind": "appeal"})
            return ReviewOpened(item.id, "appeal", appeal.id)
