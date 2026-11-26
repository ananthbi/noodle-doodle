"""Deterministic policy engine. The only component allowed to produce a Decision.

The LLM never calls this with its own opinion of risk; it receives facts (checks, signals)
gathered by tools, and the outcome is fully explainable and reproducible from the policy version.
"""
from __future__ import annotations

from .models import TIER_ORDER, CheckResult, Decision, Signal, Tier
from .packs import EffectivePolicy, PackRegistry


def _max_tier(a: Tier, b: Tier) -> Tier:
    return a if TIER_ORDER.index(a) >= TIER_ORDER.index(b) else b


def decide(registry: PackRegistry, eff: EffectivePolicy, checks: list[CheckResult],
           signals: list[Signal]) -> Decision:
    pol = registry.policy
    reasons = [f"{k} +{v}" for k, v in eff.risk_breakdown.items()]
    score = eff.base_risk
    for s in signals:
        score += s.weight
        reasons.append(f"signal:{s.code} +{s.weight}" + (f" ({s.detail})" if s.detail else ""))

    # Hard rules first: these do not depend on score.
    if eff.prohibited:
        return _decision(Tier.DECLINE, score, reasons + [f"prohibited industry in {eff.region.id}"], eff, registry)
    failed = [c for c in checks if c.status == "fail"]
    if failed:
        return _decision(Tier.DECLINE, score,
                         reasons + [f"check failed: {c.check} ({c.detail})" for c in failed], eff, registry)

    t = pol.thresholds
    tier = Tier.AUTO_APPROVE if score <= t["auto_approve_max"] else (
        Tier.CONDITIONAL if score <= t["conditional_max"] else Tier.REVIEW)

    if eff.restricted:
        tier = _max_tier(tier, Tier.REVIEW)
        reasons.append(f"restricted industry '{eff.industry.id}' requires review")
    forced = [s.code for s in signals if s.code in pol.force_review_signals]
    if forced:
        tier = _max_tier(tier, Tier.REVIEW)
        reasons.append("forced review: " + ", ".join(forced))
    if any(c.status == "review" for c in checks):
        tier = _max_tier(tier, Tier.REVIEW)
        reasons.append("a check returned 'review'")
    return _decision(tier, score, reasons, eff, registry)


def _decision(tier: Tier, score: int, reasons: list[str], eff: EffectivePolicy,
              registry: PackRegistry) -> Decision:
    limit = None
    conditions: list[str] = []
    if tier == Tier.AUTO_APPROVE:
        limit = eff.region.limits["tier1_monthly"] * eff.segment.limit_multiplier
    elif tier == Tier.CONDITIONAL:
        limit = eff.region.limits["tier2_monthly"] * eff.segment.limit_multiplier
        conditions = list(registry.policy.tier2_conditions)
    return Decision(tier=tier, risk_score=score, reasons=reasons, monthly_limit=limit,
                    currency=eff.region.currency, conditions=conditions, policy_version=eff.version)


def decide_after_review(eff: EffectivePolicy, approve: bool, analyst: str, note: str,
                        prior: Decision) -> Decision:
    """A human analyst's decision. Approved-after-review merchants start on tier-2 limits."""
    if not approve:
        return prior.model_copy(update={"tier": Tier.DECLINE, "monthly_limit": None, "conditions": [],
                                        "decided_by": f"analyst:{analyst}",
                                        "reasons": prior.reasons + [f"analyst declined: {note}"]})
    return prior.model_copy(update={
        "tier": Tier.CONDITIONAL,
        "monthly_limit": eff.region.limits["tier2_monthly"] * eff.segment.limit_multiplier,
        "conditions": ["Approved after manual review", "10% rolling reserve for 90 days"],
        "decided_by": f"analyst:{analyst}",
        "reasons": prior.reasons + [f"analyst approved: {note}"],
    })
