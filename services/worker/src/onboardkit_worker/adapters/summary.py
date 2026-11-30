"""``ReviewerSummarizer`` backed by ``onboardkit_agents.ReviewerSummaryAgent`` (FR-4.2, ADR-0015).

The worker cannot import the api's evidence pack builder, so this adapter builds the minimal
contract-shaped mapping ``ReviewEvidence.from_pack`` reads, from the worker's own store reads:
categorical profile facts, check rows, signal codes and the policy-engine risk breakdown. Every
``evidence_ref`` comes from ``onboardkit_core.evidence_refs`` (the api pack's scheme), so the
stored citations resolve when the api serves the summary.

PII: the store reads never select the business name, description, URL (only whether one exists),
signal source URLs or excerpts, and ``from_pack`` would drop them anyway. Nothing here is logged
except ids and counts. The summary is advisory and never an input to a decision (ADR-0001).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from opentelemetry import metrics, trace

from onboardkit_agents import (
    CallContext,
    CollectingTraceSink,
    IntakeKnowledge,
    LLMFactory,
    LogTraceSink,
    ReviewerSummary,
    ReviewerSummaryAgent,
    ReviewEvidence,
)
from onboardkit_core.evidence_refs import (
    POLICY_REF,
    PROFILE_REF,
    check_ref,
    risk_ref,
    signal_ref,
)
from onboardkit_policy.bundle import Bundle
from onboardkit_worker.ports import (
    BundleSource,
    CaseFactsRow,
    CaseStore,
    CheckRow,
    DecisionRow,
    ReviewSummaryDraft,
    SignalRefRow,
    SummaryClaim,
)
from onboardkit_worker.review_steps import load_pinned_bundle

STEP: Final = "reviewer_summary"
#: ``from_pack`` only asks whether the profile has a URL; the URL itself is never read.
_URL_PRESENT: Final = "present"
_MAX_CITATIONS: Final = 10

_tracer = trace.get_tracer("onboardkit_worker")
_dropped = metrics.get_meter("onboardkit_worker").create_counter(
    "onboardkit.review.summary_claims_dropped", unit="{claim}"
)


def _engine_checks(engine: DecisionRow | None) -> dict[str, Mapping[str, Any]]:
    raw = engine.inputs.get("checks") if engine is not None else None
    out: dict[str, Mapping[str, Any]] = {}
    for c in raw if isinstance(raw, list) else []:
        if isinstance(c, Mapping) and isinstance(c.get("check"), str):
            out[c["check"]] = c
    return out


def _confidence(facts: CaseFactsRow, engine: DecisionRow | None) -> float:
    """As the api's pack: the engine's effective policy, else the confirmed profile."""
    eff = engine.inputs.get("effective_policy") if engine is not None else None
    raw = eff.get("industry_confidence") if isinstance(eff, Mapping) else None
    value = raw if raw is not None else facts.industry_confidence
    try:
        return min(1.0, max(0.0, float(value))) if value is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def evidence_mapping(
    facts: CaseFactsRow,
    checks: Mapping[str, CheckRow],
    signals: tuple[SignalRefRow, ...],
    engine: DecisionRow | None,
    bundle: Bundle,
) -> dict[str, Any]:
    """The subset of OpenAPI ``ReviewCaseEvidence`` that ``ReviewEvidence.from_pack`` reads."""
    confidence = _confidence(facts, engine)
    extra = _engine_checks(engine)
    risk = None
    if engine is not None and engine.risk_score is not None:
        eff = engine.inputs.get("effective_policy")
        items = eff.get("risk_breakdown") if isinstance(eff, Mapping) else None
        th = bundle.policy.thresholds
        risk = {
            "evidence_ref": risk_ref(engine.id),
            "risk_score": engine.risk_score,
            "tier": engine.tier,
            "items": [
                {"code": str(i.get("code")), "points": int(i.get("points", 0))}
                for i in (items if isinstance(items, list) else [])
                if isinstance(i, Mapping)
            ],
            "reason_codes": list(engine.reason_codes),
            "thresholds": {
                "auto_approve_max": th.auto_approve_max,
                "conditional_max": th.conditional_max,
            },
        }
    return {
        "profile": {
            "evidence_ref": PROFILE_REF,
            "industry_id": facts.industry_id,
            "industry_confidence": confidence,
            "industry_merchant_chosen": confidence >= 1.0,
            "segment": facts.segment,
            "country": facts.country,
            "channels": list(facts.channels),
            "web_url": _URL_PRESENT if facts.has_web_url else None,
        },
        "checks": [
            {
                "evidence_ref": check_ref(name),
                "check": name,
                "status": c.status,
                "provider": c.provider,
                "match_score": c.match_score,
                "secondary_attribute_match": extra.get(name, {}).get("secondary_attribute_match"),
                "reason_code": extra.get(name, {}).get("reason_code"),
                "error_code": c.error_code,
                "category_match": (
                    extra.get(name, {}).get("category_match") if name == "web_presence" else None
                ),
            }
            for name, c in sorted(checks.items())
        ],
        "signals": [
            {
                "evidence_ref": signal_ref(s.id),
                "code": s.code,
                "source_kind": s.source_kind,
                "detector": s.detector[:64],
            }
            for s in signals
        ],
        "risk": risk,
        "policy": {
            "evidence_ref": POLICY_REF,
            "bundle_version": bundle.version,
            "required_checks": list(facts.required_checks),
            "review_sla_hours": bundle.policy.review_sla_hours,
        },
    }


def to_draft(summary: ReviewerSummary, evidence: ReviewEvidence) -> ReviewSummaryDraft | None:
    """Map the agent's output to the stored draft. Risk-item citations (``risk:<code>``) are cited
    as the risk breakdown they belong to: the contract's ``RiskItem`` has no ``evidence_ref``, so
    the api's pack only resolves the breakdown's ref."""
    parent: dict[str, str] = {}
    if evidence.risk is not None:
        parent = {i.evidence_ref: evidence.risk.evidence_ref for i in evidence.risk.items}
    claims = tuple(
        SummaryClaim(
            text=c.text,
            citations=tuple(dict.fromkeys(parent.get(r, r) for r in c.citations))[:_MAX_CITATIONS],
        )
        for c in summary.claims
    )
    if not claims:
        return None
    return ReviewSummaryDraft(
        generator=summary.generator,
        model=summary.model,
        prompt_version=summary.prompt_version,
        claims=claims,
        evidence_sha256=summary.evidence_sha256,
    )


class AgentSummarizer:
    """``ReviewerSummarizer`` port: store reads -> ``ReviewEvidence`` -> agent -> draft."""

    def __init__(self, store: CaseStore, bundles: BundleSource, llm: LLMFactory) -> None:
        self._store = store
        self._bundles = bundles
        self._llm = llm

    async def summarize(
        self, tenant_id: str, case_id: str, review_item_id: str
    ) -> ReviewSummaryDraft | None:
        with _tracer.start_as_current_span(
            "worker.review_summary.agent",
            attributes={"case.id": case_id, "review_item.id": review_item_id},
        ) as span:
            facts = await self._store.case_facts(tenant_id, case_id)
            if facts is None:
                return None
            bundle = await load_pinned_bundle(
                self._bundles, self._store, tenant_id, facts.bundle_hash
            )
            if bundle is None:  # no pinned bundle: no thresholds or SLA to describe
                span.set_attribute("summary.skipped", "no_pinned_bundle")
                return None
            engine = await self._store.engine_decision(tenant_id, case_id)
            checks = await self._store.get_checks(tenant_id, case_id)
            signals = await self._store.signal_refs(tenant_id, case_id)
            evidence = ReviewEvidence.from_pack(
                evidence_mapping(facts, checks, signals, engine, bundle)
            )
            sink = CollectingTraceSink(inner=LogTraceSink())
            llm = self._llm.build(IntakeKnowledge.from_bundle(bundle), sink)
            ctx = CallContext(step=STEP, session_id=review_item_id, rate_key=f"{STEP}:{tenant_id}")
            summary = await ReviewerSummaryAgent(llm, traces=sink).run(evidence, ctx=ctx)
            span.set_attribute("summary.generator", summary.generator)
            span.set_attribute("summary.claims", len(summary.claims))
            span.set_attribute("summary.dropped_claims", summary.dropped_claims)
            if summary.dropped_claims:
                _dropped.add(summary.dropped_claims, {"generator": summary.generator})
            return to_draft(summary, evidence)
