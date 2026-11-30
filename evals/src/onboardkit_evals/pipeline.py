"""End-to-end onboarding without services: intake -> confirm -> compose -> checks -> decide.

Mirrors the worker (``services/worker/src/onboardkit_worker/steps.py``) closely enough to exercise
the trust boundary: the intake agent drafts, the merchant confirms (optionally editing; an edited
industry gets confidence 1.0), ``compose`` pins an effective policy or waitlists, checks are
simulated from the case's scenario, and the real ``decide`` produces the outcome.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel

from onboardkit_agents import IntakeAgent
from onboardkit_agents.evidence import (
    CheckEvidence,
    PolicyEvidence,
    ProfileFacts,
    ReviewEvidence,
    RiskEvidence,
    RiskItemEvidence,
    SignalEvidence,
    SignalSourceKind,
)
from onboardkit_agents.heuristics import find_urls
from onboardkit_agents.knowledge import IntakeKnowledge
from onboardkit_agents.llm import CallContext, LLMProvider
from onboardkit_agents.llm.anthropic_provider import render_message
from onboardkit_agents.models import LLMMessage, ProfileDraft
from onboardkit_agents.tracing import AgentTrace, CollectingTraceSink, TraceSink
from onboardkit_agents.untrusted import INJECTION_SIGNAL, fence_untrusted
from onboardkit_evals.cases import CheckOverride, Edits, GoldenCase, Outcome, Page
from onboardkit_policy.bundle import Bundle
from onboardkit_policy.compose import compose
from onboardkit_policy.engine import decide
from onboardkit_policy.models import (
    CheckResult,
    Decision,
    EffectivePolicy,
    MerchantProfile,
    Signal,
    Unsupported,
)

NO_WEB_SIGNAL = "no_web_presence"
#: Confidence a correct AI classification carries in the ground-truth run (below the 1.0 reserved
#: for a merchant-chosen industry, above the low-confidence threshold).
TRUTH_AI_CONFIDENCE = 0.9

ProviderBuilder = Callable[[IntakeKnowledge, TraceSink], LLMProvider]


class SpyProvider:
    """Wraps a provider and keeps the rendered prompt of every call (PII-leak checks)."""

    def __init__(self, inner: LLMProvider) -> None:
        self._inner = inner
        self.name = inner.name
        self.prompts: list[str] = []

    async def structured[T: BaseModel](
        self,
        system: str,
        messages: Sequence[LLMMessage],
        schema: type[T],
        max_tokens: int,
        *,
        ctx: CallContext,
        input_schema: dict[str, object] | None = None,
    ) -> T:
        self.prompts.append(system + "\n" + "\n".join(render_message(m) for m in messages))
        return await self._inner.structured(
            system, messages, schema, max_tokens, ctx=ctx, input_schema=input_schema
        )


@dataclass(frozen=True, slots=True)
class PipelineResult:
    case_id: str
    draft: ProfileDraft
    profile: MerchantProfile
    outcome: Outcome
    decision: Decision | None
    effective: EffectivePolicy | None
    checks: tuple[CheckResult, ...]
    signals: tuple[Signal, ...]
    intake_signal_codes: frozenset[str]
    prompts: tuple[str, ...]
    provider: str
    traces: tuple[AgentTrace, ...]
    merchant_text_truncated: bool
    finding_patterns: frozenset[str] = field(default_factory=frozenset)


def simulate_checks(
    eff: EffectivePolicy, has_web_url: bool, overrides: dict[str, CheckOverride]
) -> tuple[list[CheckResult], list[Signal]]:
    """Every required check passes unless the case overrides it. Web presence follows the worker:
    no URL -> warn + ``no_web_presence``."""
    checks: list[CheckResult] = []
    signals: list[Signal] = []
    for name in eff.required_checks:
        o = overrides.get(name)
        if o is not None:
            checks.append(
                CheckResult(
                    check=name,
                    status=o.status,
                    provider="mock",
                    match_score=o.match_score,
                    secondary_attribute_match=o.secondary_attribute_match,
                    reason_code=o.reason_code,
                )
            )
        elif name == "web_presence":
            checks.append(
                CheckResult(check=name, status="pass" if has_web_url else "warn", provider="mock")
            )
        else:
            checks.append(CheckResult(check=name, status="pass", provider="mock"))
        if name == "web_presence" and checks[-1].status == "warn":
            signals.append(Signal(code=NO_WEB_SIGNAL, source="check.web_presence"))
    return checks, signals


def apply_edits(profile: MerchantProfile, edits: Edits | None) -> MerchantProfile:
    if edits is None:
        return profile
    update: dict[str, object] = {}
    if edits.industry_id is not None:
        # The merchant picked the industry themselves (worker confirm_and_pin).
        update |= {"industry_id": edits.industry_id, "industry_confidence": 1.0}
    if edits.segment is not None:
        update["segment"] = edits.segment
    if edits.country is not None:
        update["country"] = edits.country
    return profile.model_copy(update=update)


def _decide(
    bundle: Bundle,
    profile: MerchantProfile,
    has_web_url: bool,
    overrides: dict[str, CheckOverride],
    signals: Sequence[Signal],
) -> tuple[Outcome, Decision | None, EffectivePolicy | None, list[CheckResult], list[Signal]]:
    eff = compose(bundle, profile)
    if isinstance(eff, Unsupported):
        return "WAITLIST", None, None, [], list(signals)
    checks, check_signals = simulate_checks(eff, has_web_url, overrides)
    all_signals = [*signals, *check_signals]
    decision = decide(bundle, eff, checks, all_signals)
    return decision.tier.value, decision, eff, checks, all_signals


def ground_truth(case: GoldenCase, bundle: Bundle) -> tuple[Outcome, tuple[str, ...]]:
    """The outcome a correct pipeline would reach: the real engine on the true profile."""
    t = case.truth
    profile = MerchantProfile(
        industry_id=t.industry,
        industry_confidence=t.industry_confidence
        if t.industry_confidence is not None
        else TRUTH_AI_CONFIDENCE,
        segment=t.segment,
        country=t.country,
        confirmed=True,
    )
    profile = apply_edits(profile, case.edits)
    signals = [Signal(code=code, source="truth") for code in t.signals]
    has_url = bool(find_urls(case.text))
    outcome, decision, *_ = _decide(bundle, profile, has_url, case.checks, signals)
    return outcome, decision.reason_codes if decision else ()


class Pipeline:
    def __init__(self, bundle: Bundle, build: ProviderBuilder) -> None:
        self.bundle = bundle
        self.knowledge = IntakeKnowledge.from_bundle(bundle)
        self._build = build

    async def run(
        self,
        case_id: str,
        text: str,
        pages: Sequence[Page],
        edits: Edits | None,
        overrides: dict[str, CheckOverride],
    ) -> PipelineResult:
        sink = CollectingTraceSink()
        spy = SpyProvider(self._build(self.knowledge, sink))
        agent = IntakeAgent(spy, self.knowledge, traces=sink)
        fenced = [fence_untrusted(p.text, p.url) for p in pages]
        ctx = CallContext(step="intake", session_id=case_id, rate_key=case_id)
        result = await agent.run(text, fenced, ctx=ctx)
        draft = result.draft
        profile = apply_edits(draft.to_merchant_profile(confirmed=True), edits)
        outcome, decision, eff, checks, signals = _decide(
            self.bundle, profile, draft.web_url is not None, overrides, result.signals
        )
        return PipelineResult(
            case_id=case_id,
            draft=draft,
            profile=profile,
            outcome=outcome,
            decision=decision,
            effective=eff,
            checks=tuple(checks),
            signals=tuple(signals),
            intake_signal_codes=frozenset(s.code for s in result.signals),
            prompts=tuple(spy.prompts),
            provider=result.provider,
            traces=result.traces,
            merchant_text_truncated=result.merchant_text_truncated,
            finding_patterns=frozenset(f.finding.pattern_id for f in result.findings),
        )


def _source_kind(source: str) -> SignalSourceKind:
    if source == "merchant_message":
        return "merchant_message"
    if source.startswith("web:"):
        return "website"
    if source.startswith("check."):
        return "check"
    return "system"


def _detector(code: str, source: str) -> str:
    if code == INJECTION_SIGNAL:
        return "injection_heuristic"
    return source.split(".", 1)[0].split(":", 1)[0] or "system"


def evidence_from_result(result: PipelineResult, bundle: Bundle) -> ReviewEvidence | None:
    """The evidence pack a reviewer would see for this run, projected for the summary agent."""
    if result.decision is None or result.effective is None:
        return None
    d, eff, p = result.decision, result.effective, result.profile
    pol = bundle.policy
    return ReviewEvidence(
        profile=ProfileFacts(
            evidence_ref="profile:confirmed",
            industry_id=eff.industry_id,
            industry_confidence=eff.industry_confidence,
            industry_merchant_chosen=eff.industry_confidence >= 1.0,
            segment=p.segment,
            country=p.country,
            channels=tuple(dict.fromkeys(p.channels)),
            has_web_url=p.web_url is not None,
        ),
        checks=tuple(
            CheckEvidence(
                evidence_ref=f"check:{c.check}",
                check=c.check,
                status=c.status,
                provider=c.provider,
                match_score=c.match_score,
                secondary_attribute_match=c.secondary_attribute_match,
                reason_code=c.reason_code,
                error_code=c.error_code,
            )
            for c in result.checks
        ),
        signals=tuple(
            SignalEvidence(
                evidence_ref=f"signal:s{n}",
                code=s.code,
                source_kind=_source_kind(s.source),
                detector=_detector(s.code, s.source),
            )
            for n, s in enumerate(result.signals, start=1)
        ),
        risk=RiskEvidence(
            evidence_ref="risk:decision",
            risk_score=d.risk_score,
            tier=d.tier,
            items=tuple(
                RiskItemEvidence(evidence_ref=f"risk:{i.code}", code=i.code, points=i.points)
                for i in d.risk_breakdown
            ),
            reason_codes=d.reason_codes,
            auto_approve_max=pol.thresholds.auto_approve_max,
            conditional_max=pol.thresholds.conditional_max,
        ),
        policy=PolicyEvidence(
            evidence_ref="policy:bundle",
            bundle_version=d.bundle_version,
            required_checks=eff.required_checks,
            review_sla_hours=pol.review_sla_hours,
        ),
    )
