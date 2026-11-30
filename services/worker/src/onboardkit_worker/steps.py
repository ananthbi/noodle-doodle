"""Onboarding workflow steps: plain async functions over ports (ADR-0005: engine-agnostic
activities).

Rules every step follows:
- Inputs and outputs are ids, codes and numbers only (they are checkpointed in DBOS system tables).
- All I/O happens here, never in the workflow body. External calls run before the state transaction.
- Each state change is one guarded ``CaseStore.apply`` so a re-executed step is a no-op.
- Failures fail closed: a check that errors becomes ``status=error`` (policy -> T3); a policy
failure
  becomes a T3 decision. Nothing here can approve or decline on its own (ADR-0001).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

import structlog
from opentelemetry import trace

from onboardkit_agents import (
    CollectingTraceSink,
    IntakeAgent,
    IntakeKnowledge,
    LLMFactory,
    LogTraceSink,
    ProfileDraft,
    agent_copy,
    fence_untrusted,
    find_urls,
    rank_integrations,
)
from onboardkit_agents.llm import CallContext
from onboardkit_policy import (
    Bundle,
    CheckResult,
    Decision,
    EffectivePolicy,
    MerchantProfile,
    PolicyError,
    Signal,
    Tier,
    Unsupported,
    compose,
    decide,
)
from onboardkit_policy.templates import render_decision, render_template
from onboardkit_worker.config import WorkerConfig
from onboardkit_worker.ports import (
    AgentMessage,
    AuditSpec,
    BundleSource,
    CaseRow,
    CaseStore,
    CheckNotTerminal,
    CheckUpsert,
    Clock,
    DecisionInsert,
    EventSpec,
    FetcherPort,
    IdFactory,
    Mutation,
    NoDecisionWithInputs,
    NoOpenPayment,
    NoopSummarizer,
    NotPinned,
    PaymentComplete,
    PaymentInsert,
    PolicyBundleInsert,
    ReviewerSummarizer,
    RevisionIs,
    SignalInsert,
    StatusIn,
    VaultPort,
)
from onboardkit_worker.review_steps import ReviewSteps

if TYPE_CHECKING:
    from onboardkit_providers.protocols import (
        HostedKybProvider,
        KybProvider,
        KycProvider,
        PaymentsProvider,
    )

_log = structlog.get_logger("onboardkit_worker")

# decisions is append-only and can't be erased later, so it keeps only categorical facts.
# The name (often a sole proprietor's own name), free-text description and URL stay in
# cases.profile, which can be shredded. decide() never reads them (data-model.md).
_IDENTIFYING_PROFILE_FIELDS: set[str] = {"business_name", "description", "web_url"}
_tracer = trace.get_tracer("onboardkit_worker")

KYC_CHECKS = frozenset({"identity", "tax_id"})
SIGNAL_INJECTION = "prompt_injection_suspected"
SIGNAL_NO_WEB = "no_web_presence"
FAIL_CLOSED_TEMPLATE = "decision.t3_review"
ProviderCode = Literal["persona", "opensanctions", "middesk", "paypal", "fetcher", "mock"]
_KNOWN_PROVIDERS: frozenset[str] = frozenset(
    {"persona", "opensanctions", "middesk", "paypal", "fetcher", "mock"}
)

SignalPair = tuple[str, str]  # (code, source)
_SANCTIONS_FIELDS = (
    "status",
    "provider",
    "match_score",
    "secondary_attribute_match",
    "reason_code",
    "error_code",
)


# ------------------------------------------------------------------ step outputs (checkpointed)
@dataclass(frozen=True, slots=True)
class IntakeOutcome:
    applied: bool
    revision: int
    signals: tuple[SignalPair, ...]
    llm_provider: str


@dataclass(frozen=True, slots=True)
class PinOutcome:
    kind: Literal["pinned", "waitlisted", "stale"]
    required_checks: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CheckOutcome:
    results: tuple[CheckResult, ...]
    signals: tuple[SignalPair, ...] = ()


@dataclass(frozen=True, slots=True)
class KycStart:
    inquiry_id: str | None
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class DecisionOutcome:
    decision_id: str
    tier: str
    fail_closed: bool = False


@dataclass(frozen=True, slots=True)
class OrderOutcome:
    order_id: str | None
    provider: str | None
    amount_minor: int
    currency: str
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class LiveOutcome:
    applied: bool
    ttft_seconds: float | None


@dataclass
class Deps:
    store: CaseStore
    fetcher: FetcherPort
    vault: VaultPort
    bundles: BundleSource
    kyc: KycProvider
    payments: PaymentsProvider
    llm: LLMFactory
    clock: Clock
    ids: IdFactory
    vendor_mode: Literal["mock", "sandbox"] = "mock"
    cfg: WorkerConfig = field(default_factory=WorkerConfig)
    #: US KYB results (Middesk; the create goes through the vault forward). None -> fail closed.
    kyb: KybProvider | None = None
    #: CA KYB via a vendor-hosted inquiry (Persona KYB). None -> fail closed.
    kyb_hosted: HostedKybProvider | None = None
    #: Advisory reviewer summary port (agents lane); the default never produces one.
    summarizer: ReviewerSummarizer = field(default_factory=NoopSummarizer)


def _provider_code(name: str | None) -> ProviderCode:
    if name in _KNOWN_PROVIDERS:
        return name  # type: ignore[return-value]
    return "mock"


def _error_code(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "timeout"
    name = type(exc).__name__
    return {
        "VendorTimeoutError": "vendor_timeout",
        "VendorUnavailableError": "vendor_unavailable",
        "CircuitOpenError": "vendor_unavailable",
        "VendorRejectedError": "vendor_rejected",
        "VendorResponseInvalidError": "vendor_response_invalid",
        "NotFinalError": "vendor_not_final",
        "HTTPStatusError": "upstream_http_error",
    }.get(name, "internal_error")


def _check_error(check: str, provider: str, code: str) -> CheckResult:
    return CheckResult(check=check, status="error", provider=provider, error_code=code)


def _signals(pairs: Sequence[SignalPair]) -> list[Signal]:
    return [Signal(code=c, source=s) for c, s in dict.fromkeys(pairs)]


#: Statuses from which the confirm step may pin (see `confirm_and_pin`).
_CONFIRMABLE = frozenset({"awaiting_confirmation", "verifying"})


def _draft(case: CaseRow) -> ProfileDraft:
    return ProfileDraft.model_validate(dict(case.profile or {}))


class OnboardingSteps(ReviewSteps):
    def __init__(self, deps: Deps, tenant_id: str) -> None:
        self.d = deps
        self.tenant_id = tenant_id

    # ------------------------------------------------------------ helpers
    def _msg(self, template_id: str, body: str | None = None) -> AgentMessage:
        return AgentMessage(self.d.ids.new("msg"), template_id, body or agent_copy(template_id))

    @staticmethod
    def _msg_event(m: AgentMessage) -> EventSpec:
        return EventSpec("agent.message", {"message_id": m.id, "template_id": m.template_id})

    def _check_completed(self, case_id: str, r: CheckResult, ms: int, attempt: int) -> EventSpec:
        return EventSpec(
            "check.completed",
            {
                "case_id": case_id,
                "check": r.check,
                "status": r.status,
                "provider": _provider_code(r.provider),
                "vendor_mode": self.d.vendor_mode,
                "match_score": r.match_score,
                "error_code": r.error_code,
                "duration_ms": max(0, ms),
                "attempt": attempt,
            },
        )

    async def _persist_results(
        self,
        case: CaseRow,
        results: Sequence[CheckResult],
        ms: int,
        refs: Mapping[str, str] | None = None,
    ) -> None:
        refs = refs or {}
        upserts = tuple(
            CheckUpsert(
                check=r.check,
                status=r.status,
                provider=_provider_code(r.provider),
                vendor_mode=self.d.vendor_mode,
                vendor_ref=refs.get(r.check),
                match_score=r.match_score,
                error_code=r.error_code,
                completed=True,
            )
            for r in results
        )
        await self.d.store.apply(
            Mutation(
                tenant_id=case.tenant_id,
                case_id=case.id,
                guards=(
                    StatusIn(frozenset({"verifying"})),
                    *(CheckNotTerminal(r.check) for r in results),
                ),
                checks=upserts,
                events=tuple(self._check_completed(case.id, r, ms, 1) for r in results),
            )
        )

    # ------------------------------------------------------------ 1. intake
    async def intake(self, case_id: str) -> IntakeOutcome:
        """fetch -> scan -> draft for the latest merchant input, then persist the new draft
        revision."""
        d = self.d
        with _tracer.start_as_current_span("worker.intake", attributes={"case.id": case_id}):
            case = await d.store.get_case(self.tenant_id, case_id)
            if case.status not in ("intake", "awaiting_confirmation"):
                return IntakeOutcome(False, case.profile_revision, (), "none")
            text = await d.store.merchant_text(case.tenant_id, case_id)
            pages = []
            digests: dict[str, str | None] = {}
            for url in find_urls(text)[: d.cfg.max_fetch_urls]:
                try:
                    async with asyncio.timeout(d.cfg.fetch_step_timeout_s):
                        res = await d.fetcher.fetch(url)
                except Exception as exc:  # fetch problems never block intake
                    _log.info("intake.fetch_failed", case_id=case_id, error=_error_code(exc))
                    continue
                if res.blocked_reason is None and res.text:
                    pages.append(fence_untrusted(res.text, url))
                    digests[url] = res.content_sha256

            bundle = d.bundles.current(case.tenant_id)
            knowledge = IntakeKnowledge.from_bundle(bundle)
            sink = CollectingTraceSink(inner=LogTraceSink())
            agent = IntakeAgent(d.llm.build(knowledge, sink), knowledge, traces=sink)
            ctx = CallContext(step="intake", session_id=case_id, rate_key=case.merchant_id)
            result = await agent.run(text, pages, ctx=ctx)

            draft = result.draft
            revision = case.profile_revision + 1
            complete = draft.industry_id != "_unknown" and draft.segment and draft.country
            # A missing country is asked for directly: without it nothing can be decided (compose).
            msg = self._msg(
                "agent.draft_ready"
                if complete
                else "agent.draft_needs_detail"
                if draft.country
                else "agent.country_needed"
            )
            pairs = tuple((s.code, s.source) for s in result.signals)
            codes = sorted({c for c, _ in pairs})
            accepted = next((t for t in reversed(result.traces) if t.validation == "valid"), None)
            applied = await d.store.apply(
                Mutation(
                    tenant_id=case.tenant_id,
                    case_id=case_id,
                    guards=(
                        StatusIn(frozenset({"intake", "awaiting_confirmation"})),
                        RevisionIs(case.profile_revision),
                    ),
                    case_updates={
                        "profile": draft.model_dump(mode="json"),
                        "profile_revision": revision,
                        "status": "awaiting_confirmation",
                    },
                    agent_messages=(msg,),
                    signals=self._injection_signals(result.findings, digests),
                    events=(
                        EventSpec(
                            "profile.drafted",
                            {
                                "case_id": case_id,
                                "profile_revision": revision,
                                "industry_id": draft.industry_id,
                                "industry_confidence": draft.industry_confidence,
                                "segment": draft.segment,
                                "country": draft.country,
                                "channels": list(draft.channels),
                                "has_web_url": draft.web_url is not None,
                                "signal_codes": codes,
                                "llm_provider": "anthropic"
                                if result.provider == "anthropic"
                                else "offline",
                            },
                        ),
                        self._msg_event(msg),
                    ),
                    audit=(
                        AuditSpec(
                            action="profile.drafted",
                            object_type="case",
                            object_id=case_id,
                            details={
                                "profile_revision": revision,
                                "signal_codes": codes,
                                "signal_sources": sorted({s for _, s in pairs}),
                                "injection_patterns": sorted(
                                    {f.finding.pattern_id for f in result.findings}
                                ),
                                "pages_fetched": len(pages),
                                "llm": [
                                    {
                                        "provider": t.provider,
                                        "model": t.model,
                                        "input_tokens": t.input_tokens,
                                        "output_tokens": t.output_tokens,
                                        "cost_usd": t.cost_usd,
                                        "latency_ms": t.latency_ms,
                                        "validation": t.validation,
                                        "fallback_reason": t.fallback_reason,
                                    }
                                    for t in result.traces
                                ],
                                "accepted_provider": accepted.provider if accepted else None,
                            },
                        ),
                    ),
                )
            )
            return IntakeOutcome(
                applied, revision if applied else case.profile_revision, pairs, result.provider
            )

    def _injection_signals(
        self, findings: Sequence[Any], digests: Mapping[str, str | None]
    ) -> tuple[SignalInsert, ...]:
        """Injection findings as evidence for the analyst (J3): website hits keep the source URL
        and the capped, escaped excerpt (database only, never logs/events/step outputs); chat
        hits reference the merchant message source only."""
        rows: list[SignalInsert] = []
        for f in findings:
            detector = f"injection_heuristic:{f.finding.pattern_id}"[:64]
            if f.source == "merchant_message":
                rows.append(
                    SignalInsert(
                        self.d.ids.new("sig"), SIGNAL_INJECTION, "merchant_message", detector
                    )
                )
                continue
            excerpt = f.finding.excerpt[:1000] or None
            rows.append(
                SignalInsert(
                    self.d.ids.new("sig"),
                    SIGNAL_INJECTION,
                    "website",
                    detector,
                    source_url=str(f.source)[:2048] or None,
                    excerpt=excerpt,
                    excerpt_truncated=len(f.finding.excerpt) > 1000,
                    content_sha256=digests.get(f.source),
                )
            )
        return tuple(rows)

    # ------------------------------------------------------------ 4. confirm + pin
    async def confirm_and_pin(
        self, case_id: str, revision: int, edited: tuple[str, ...]
    ) -> PinOutcome:
        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        if case.bundle_hash is not None and case.profile_confirmed_revision == revision:
            # Replay after a committed pin (crash before DBOS recorded this step's output).
            if case.status == "waitlisted":
                return PinOutcome("waitlisted")
            return PinOutcome("pinned", case.required_checks)
        # The api applies the merchant's edits and moves the case to `verifying` before it sends
        # `merchant.confirmed` (coordination.md, Core/API), so both statuses are confirmable here.
        if (
            case.status not in _CONFIRMABLE
            or case.profile_revision != revision
            or case.bundle_hash is not None
        ):
            return PinOutcome("stale")
        bundle = d.bundles.current(case.tenant_id)
        profile = _draft(case).to_merchant_profile(confirmed=True)
        if "industry_id" in edited:
            # The merchant picked the industry themselves (Policy note: confidence 1.0).
            profile = profile.model_copy(update={"industry_confidence": 1.0})
        eff = compose(bundle, profile)
        now = d.clock.now()
        pin = {
            "profile_confirmed_revision": revision,
            "profile_confirmed_at": now,
            "bundle_hash": bundle.hash,
            "bundle_version": bundle.version,
        }
        allowed_edits = {
            "business_name",
            "description",
            "industry_id",
            "segment",
            "country",
            "channels",
            "web_url",
            "expected_monthly_volume",
        }
        confirmed_evt = {
            "case_id": case_id,
            "profile_revision": revision,
            "edited_fields": sorted(set(edited) & allowed_edits),
            "bundle_hash": bundle.hash,
            "bundle_version": bundle.version,
        }
        guards = (StatusIn(_CONFIRMABLE), RevisionIs(revision), NotPinned())
        # ADR-0002: the pinned bundle is stored with the pin, so analyst decisions and replay use
        # it after the packs change.
        stored = PolicyBundleInsert(bundle.hash, bundle.version, bundle.canonical_json())
        audit = AuditSpec(
            "profile.confirmed", "case", case_id, {"profile_revision": revision}, bundle.hash
        )
        if isinstance(eff, Unsupported):
            body = _render_or_default(bundle, eff.template_id, {"country_name": eff.country or ""})
            msg = self._msg(eff.template_id, body)
            applied = await d.store.apply(
                Mutation(
                    case.tenant_id,
                    case_id,
                    guards,
                    case_updates={**pin, "status": "waitlisted", "required_checks": []},
                    bundle_insert=stored,
                    agent_messages=(msg,),
                    events=(
                        EventSpec("profile.confirmed", {**confirmed_evt, "required_checks": []}),
                        EventSpec(
                            "case.waitlisted",
                            {"template_id": eff.template_id, "reason": eff.reason},
                        ),
                        self._msg_event(msg),
                    ),
                    audit=(
                        audit,
                        AuditSpec("case.waitlisted", "case", case_id, {"reason": eff.reason}),
                    ),
                )
            )
            return PinOutcome("waitlisted" if applied else "stale")

        checks = tuple(eff.required_checks)
        msg = self._msg("agent.checks_started")
        applied = await d.store.apply(
            Mutation(
                case.tenant_id,
                case_id,
                guards,
                case_updates={**pin, "status": "verifying", "required_checks": list(checks)},
                bundle_insert=stored,
                checks=tuple(CheckUpsert(check=c, status="pending") for c in checks),
                agent_messages=(msg,),
                events=(
                    EventSpec(
                        "profile.confirmed", {**confirmed_evt, "required_checks": list(checks)}
                    ),
                    self._msg_event(msg),
                ),
                audit=(audit,),
            )
        )
        return PinOutcome("pinned" if applied else "stale", checks)

    # ------------------------------------------------------------ 5. checks
    async def kyc_start(self, case_id: str) -> KycStart:
        """Create (or reuse) the hosted identity inquiry; the merchant completes it in the vendor
        flow."""
        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        existing = (await d.store.get_checks(case.tenant_id, case_id)).get("identity")
        if existing and existing.vendor_ref:
            return KycStart(existing.vendor_ref)
        try:
            async with asyncio.timeout(d.cfg.vendor_step_timeout_s):
                inquiry = await d.kyc.create_inquiry(case_id, case.tenant_id)
        except Exception as exc:
            return KycStart(None, _error_code(exc))
        msg = self._msg("agent.identity_action")
        await d.store.apply(
            Mutation(
                case.tenant_id,
                case_id,
                (StatusIn(frozenset({"verifying"})), CheckNotTerminal("identity")),
                checks=(
                    CheckUpsert(
                        check="identity",
                        status="action_required",
                        provider=_provider_code(d.kyc.name),
                        vendor_mode=d.vendor_mode,
                        vendor_ref=inquiry.id,
                        action_url=inquiry.hosted_url,
                    ),
                ),
                agent_messages=(msg,),
                events=(
                    EventSpec("check.started", {"check": "identity"}),
                    EventSpec(
                        "check.action_required",
                        {"check": "identity", "action_url": inquiry.hosted_url},
                    ),
                    self._msg_event(msg),
                ),
            )
        )
        return KycStart(inquiry.id)

    async def kyc_collect(
        self, case_id: str, inquiry_id: str | None, start_error: str | None, wanted: tuple[str, ...]
    ) -> CheckOutcome:
        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        started = time.monotonic()
        results: list[CheckResult] = []
        if inquiry_id is None:
            code = start_error or "vendor_unavailable"
            results = [
                CheckResult(check=c, status="error", provider="persona", error_code=code)
                for c in wanted
            ]
        else:
            try:
                async with asyncio.timeout(d.cfg.vendor_step_timeout_s):
                    got = {r.check: r for r in await d.kyc.get_inquiry_checks(inquiry_id)}
            except Exception as exc:
                code = _error_code(exc)
                got = {
                    c: CheckResult(check=c, status="error", provider="persona", error_code=code)
                    for c in wanted
                }
            for c in wanted:
                results.append(
                    got.get(c)
                    or CheckResult(
                        check=c, status="error", provider="persona", error_code="result_missing"
                    )
                )
        ms = int((time.monotonic() - started) * 1000)
        await self._persist_results(
            case, results, ms, {"identity": inquiry_id} if inquiry_id else None
        )
        return CheckOutcome(tuple(results))

    async def sanctions(self, case_id: str) -> CheckOutcome:
        """Screen via the vault's forward proxy: the worker sends a token, never the name itself."""
        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        draft = _draft(case)
        started = time.monotonic()
        try:
            if not draft.business_name:
                raise LookupError("subject_missing")
            async with asyncio.timeout(d.cfg.vendor_step_timeout_s):
                token = await d.vault.tokenize(
                    case.tenant_id, case.merchant_id, "business_name", draft.business_name
                )
                resp = await d.vault.forward(
                    case.tenant_id,
                    vendor="opensanctions",
                    operation="screen",
                    tokens={"name": token},
                    params={"entity_type": "company", "country": draft.country},
                )
            fields = {k: resp[k] for k in _SANCTIONS_FIELDS if resp.get(k) is not None}
            result = CheckResult.model_validate({**fields, "check": "sanctions"})
        except LookupError:
            result = _check_error("sanctions", "opensanctions", "subject_missing")
        except Exception as exc:
            result = _check_error("sanctions", "opensanctions", _error_code(exc))
        await self._persist_results(case, [result], int((time.monotonic() - started) * 1000))
        return CheckOutcome((result,))

    async def web_presence(self, case_id: str) -> CheckOutcome:
        """Re-fetch the merchant-confirmed URL through the fetcher and assess it (no page text
        kept)."""
        from onboardkit_providers.web_presence import assess_web_presence

        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        url = _draft(case).web_url
        started = time.monotonic()
        if url is None:
            result = assess_web_presence(None, "", "no_url")
        else:
            try:
                async with asyncio.timeout(d.cfg.fetch_step_timeout_s):
                    res = await d.fetcher.fetch(url)
                result = assess_web_presence(res.status, res.text, res.blocked_reason)
            except Exception as exc:
                result = CheckResult(
                    check="web_presence",
                    status="error",
                    provider="fetcher",
                    error_code=_error_code(exc),
                )
        signals: tuple[SignalPair, ...] = ()
        if result.status == "warn":
            signals = ((SIGNAL_NO_WEB, "check.web_presence"),)
        await self._persist_results(case, [result], int((time.monotonic() - started) * 1000))
        return CheckOutcome((result,), signals)

    async def manual_check(self, case_id: str, check: str) -> CheckOutcome:
        """Checks with no automated executor in M1 (documents, KYB, ...) need a document ->
        review."""
        case = await self.d.store.get_case(self.tenant_id, case_id)
        result = CheckResult(check=check, status="needs_document", provider=None)
        await self._persist_results(case, [result], 0)
        return CheckOutcome((result,))

    # ------------------------------------------------------------ 6. decide
    async def decide(
        self, case_id: str, checks: tuple[CheckResult, ...], signals: tuple[SignalPair, ...]
    ) -> DecisionOutcome:
        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        with _tracer.start_as_current_span("worker.decide", attributes={"case.id": case_id}):
            try:
                return await self._decide(case, checks, signals)
            except Exception as exc:  # fail closed: policy/engine/store errors -> T3
                _log.warning("decide.fail_closed", case_id=case_id, error=_error_code(exc))
                return await self.fail_closed(case_id, "policy_error")

    async def _decide(
        self, case: CaseRow, checks: tuple[CheckResult, ...], signals: tuple[SignalPair, ...]
    ) -> DecisionOutcome:
        d = self.d
        if case.bundle_hash is None:
            raise PolicyError("no pinned bundle")
        profile = _draft(case).to_merchant_profile(confirmed=True)
        bundle = await self.pinned_bundle(case)
        mismatch = bundle is None
        if bundle is None:  # pinned bundle unavailable: the engine sees the mismatch and returns T3
            bundle = d.bundles.current(case.tenant_id)
        eff = compose(bundle, profile)
        if isinstance(eff, Unsupported):
            raise PolicyError("composition changed after pinning")
        if mismatch:
            eff = eff.model_copy(update={"bundle_hash": case.bundle_hash})
        sigs = _signals(signals)
        decision = decide(bundle, eff, list(checks), sigs)
        return await self._record_decision(case, bundle, eff, profile, decision, checks, sigs)

    async def _record_decision(
        self,
        case: CaseRow,
        bundle: Bundle,
        eff: EffectivePolicy,
        profile: MerchantProfile,
        decision: Decision,
        checks: Sequence[CheckResult],
        sigs: Sequence[Signal],
    ) -> DecisionOutcome:
        d = self.d
        status = {
            Tier.T1_AUTO_APPROVE: "awaiting_payment",
            Tier.T2_CONDITIONAL: "awaiting_payment",
            Tier.T3_REVIEW: "in_review",
            Tier.DECLINE: "declined",
        }[decision.tier]
        limit = decision.monthly_limit
        dec_id = d.ids.new("dec")
        msg = self._msg(decision.template_id, render_decision(bundle, eff, decision))
        inputs = {
            "effective_policy": eff.model_dump(mode="json"),
            "profile": profile.model_dump(mode="json", exclude=_IDENTIFYING_PROFILE_FIELDS),
            "checks": [c.model_dump(mode="json") for c in checks],
            "signals": [s.model_dump(mode="json") for s in sigs],
        }
        applied = await d.store.apply(
            Mutation(
                case.tenant_id,
                case.id,
                (StatusIn(frozenset({"verifying"})), NoDecisionWithInputs(decision.inputs_hash)),
                case_updates={"status": status},
                decision=DecisionInsert(
                    id=dec_id,
                    tier=decision.tier.value,
                    risk_score=decision.risk_score,
                    reason_codes=tuple(decision.reason_codes),
                    condition_codes=tuple(c.code for c in decision.conditions),
                    monthly_limit_minor=limit.amount_minor if limit else None,
                    currency=limit.currency if limit else None,
                    legal_prohibition=decision.legal_prohibition,
                    template_id=decision.template_id,
                    bundle_hash=decision.bundle_hash,
                    bundle_version=decision.bundle_version,
                    inputs=inputs,
                    inputs_sha256=decision.inputs_hash,
                ),
                agent_messages=(msg,),
                events=(
                    EventSpec("case.decided", _decided_payload(case.id, dec_id, decision)),
                    self._msg_event(msg),
                ),
                audit=(
                    AuditSpec(
                        "case.decided",
                        "decision",
                        dec_id,
                        {"tier": decision.tier.value, "reason_codes": list(decision.reason_codes)},
                        decision.bundle_hash,
                    ),
                ),
            )
        )
        if not applied:
            fresh = await d.store.get_case(self.tenant_id, case.id)
            tier = {
                "awaiting_payment": decision.tier.value,
                "in_review": "T3_REVIEW",
                "declined": "DECLINE",
            }.get(fresh.status, decision.tier.value)
            return DecisionOutcome("already_recorded", tier)
        return DecisionOutcome(dec_id, decision.tier.value)

    async def fail_closed(self, case_id: str, reason: str) -> DecisionOutcome:
        """Park the case in review when the normal decision path cannot complete.

        This is the ADR-0001 fail-closed path ("errors -> T3"): never approve, never decline. A T3
        decision row is written when a bundle is pinned (decisions need one); before pinning the
        case is only moved to ``in_review`` with an audit entry.
        """
        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        if case.status in ("in_review", "declined", "live", "awaiting_payment", "waitlisted"):
            return DecisionOutcome("unchanged", "T3_REVIEW", fail_closed=True)
        msg = self._msg(FAIL_CLOSED_TEMPLATE, agent_copy("agent.in_review"))
        decision: DecisionInsert | None = None
        events: list[EventSpec] = [self._msg_event(msg)]
        dec_id = "none"
        if case.bundle_hash and case.bundle_version:
            dec_id = d.ids.new("dec")
            inputs = {"fail_closed": reason, "case_status": case.status}
            sha = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
            decision = DecisionInsert(
                id=dec_id,
                tier="T3_REVIEW",
                risk_score=0,
                reason_codes=(reason,),
                condition_codes=(),
                monthly_limit_minor=None,
                currency=None,
                legal_prohibition=False,
                template_id=FAIL_CLOSED_TEMPLATE,
                bundle_hash=case.bundle_hash,
                bundle_version=case.bundle_version,
                inputs=inputs,
                inputs_sha256=sha,
            )
            events.insert(
                0,
                EventSpec(
                    "case.decided",
                    {
                        "case_id": case_id,
                        "decision_id": dec_id,
                        "tier": "T3_REVIEW",
                        "risk_score": 0,
                        "reason_codes": [reason],
                        "monthly_limit": None,
                        "condition_codes": [],
                        "legal_prohibition": False,
                        "bundle_hash": case.bundle_hash,
                        "bundle_version": case.bundle_version,
                        "decided_by_kind": "policy_engine",
                    },
                ),
            )
        await d.store.apply(
            Mutation(
                case.tenant_id,
                case_id,
                (StatusIn(frozenset({"intake", "awaiting_confirmation", "verifying"})),),
                case_updates={"status": "in_review"},
                decision=decision,
                agent_messages=(msg,),
                events=tuple(events),
                audit=(
                    AuditSpec(
                        "case.fail_closed", "case", case_id, {"reason": reason}, case.bundle_hash
                    ),
                ),
            )
        )
        return DecisionOutcome(dec_id, "T3_REVIEW", fail_closed=True)

    # ------------------------------------------------------------ 7. integrate + first payment
    async def recommend_and_order(self, case_id: str) -> OrderOutcome:
        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        bundle = await self.pinned_bundle(case) or d.bundles.current(case.tenant_id)
        draft = _draft(case)
        eff = compose(bundle, draft.to_merchant_profile(confirmed=True))
        currency = eff.currency if isinstance(eff, EffectivePolicy) else "USD"
        prefs = eff.integration_preferences if isinstance(eff, EffectivePolicy) else ()
        amount = d.cfg.test_payment_minor
        existing = await d.store.get_open_payment(case.tenant_id, case_id)
        if existing is not None:
            return OrderOutcome(
                existing.order_id, existing.provider, existing.amount_minor, existing.currency
            )
        rec = rank_integrations(draft, bundle.integrations, prefs)
        try:
            async with asyncio.timeout(d.cfg.vendor_step_timeout_s):
                order = await d.payments.create_test_order(case_id, amount, currency)
        except Exception as exc:
            code = _error_code(exc)
            _log.warning("payment.create_failed", case_id=case_id, error=code)
            return OrderOutcome(None, None, amount, currency, code)
        provider = "mock" if d.vendor_mode == "mock" else "paypal"
        msg = self._msg("agent.payment_link_ready")
        money = {"amount_minor": order.amount_minor, "currency": order.currency}
        await d.store.apply(
            Mutation(
                case.tenant_id,
                case_id,
                (StatusIn(frozenset({"awaiting_payment"})), NoOpenPayment()),
                case_updates={"integration": rec.model_dump(mode="json")},
                payment_insert=PaymentInsert(
                    id=d.ids.new("pay"),
                    provider=provider,
                    order_id=order.order_id,
                    amount_minor=order.amount_minor,
                    currency=order.currency,
                    approve_url=order.approve_url,
                    sandbox=True,
                ),
                agent_messages=(msg,),
                events=(
                    EventSpec(
                        "integration.recommended", {"primary_integration_id": rec.primary.id}
                    ),
                    EventSpec(
                        "payment.link_created", {"approve_url": order.approve_url, "amount": money}
                    ),
                    self._msg_event(msg),
                ),
                audit=(
                    AuditSpec(
                        "payment.link_created", "case", case_id, {"order_id": order.order_id}
                    ),
                ),
            )
        )
        return OrderOutcome(order.order_id, provider, order.amount_minor, order.currency)

    async def mark_live(
        self,
        case_id: str,
        order_id: str,
        tier: str,
        amount_minor: int | None = None,
        currency: str | None = None,
    ) -> LiveOutcome:
        """Verified payment webhook arrived: record payment.completed, go LIVE and record TTFT
        (FR-5.3). A capture whose amount or currency differs from the order, or that carries no
        amount or currency at all, does not count (threat model G9)."""
        d = self.d
        case = await d.store.get_case(self.tenant_id, case_id)
        payment = await d.store.get_open_payment(case.tenant_id, case_id)
        if payment is None or payment.order_id != order_id:
            return LiveOutcome(False, None)
        if (
            amount_minor is None
            or currency is None
            or amount_minor != payment.amount_minor
            or currency.upper() != payment.currency
        ):
            _log.warning("payment.amount_mismatch", case_id=case_id, order_id=order_id)
            return LiveOutcome(False, None)
        now = d.clock.now()
        ttft = round(max(0.0, (now - case.created_at).total_seconds()), 3)
        msg = self._msg("agent.live")
        applied = await d.store.apply(
            Mutation(
                case.tenant_id,
                case_id,
                (StatusIn(frozenset({"awaiting_payment"})),),
                case_updates={"status": "live", "live_at": now, "ttft_seconds": ttft},
                payment_complete=PaymentComplete(payment.provider, order_id),
                agent_messages=(msg,),
                events=(
                    EventSpec(
                        "payment.completed",
                        {
                            "case_id": case_id,
                            "provider": payment.provider
                            if payment.provider in ("paypal", "mock")
                            else "mock",
                            "order_id": order_id,
                            "amount": {
                                "amount_minor": payment.amount_minor,
                                "currency": payment.currency,
                            },
                            "sandbox": payment.sandbox,
                        },
                    ),
                    EventSpec(
                        "case.live",
                        {
                            "case_id": case_id,
                            "tier": tier,
                            "ttft_seconds": ttft,
                            "live_at": _rfc3339(now),
                        },
                    ),
                    self._msg_event(msg),
                ),
                audit=(
                    AuditSpec(
                        "case.live", "case", case_id, {"ttft_seconds": ttft, "order_id": order_id}
                    ),
                ),
            )
        )
        return LiveOutcome(applied, ttft if applied else None)


def _rfc3339(ts: datetime) -> str:
    return ts.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _decided_payload(case_id: str, decision_id: str, decision: Decision) -> dict[str, Any]:
    limit = decision.monthly_limit
    return {
        "case_id": case_id,
        "decision_id": decision_id,
        "tier": decision.tier.value,
        "risk_score": decision.risk_score,
        "reason_codes": list(decision.reason_codes),
        "monthly_limit": {"amount_minor": limit.amount_minor, "currency": limit.currency}
        if limit
        else None,
        "condition_codes": [c.code for c in decision.conditions],
        "legal_prohibition": decision.legal_prohibition,
        "bundle_hash": decision.bundle_hash,
        "bundle_version": decision.bundle_version,
        "decided_by_kind": decision.decided_by_kind,
    }


def _render_or_default(bundle: Bundle, template_id: str, variables: Mapping[str, str]) -> str:
    try:
        return render_template(bundle, template_id, dict(variables))
    except PolicyError:
        return agent_copy("agent.in_review")
