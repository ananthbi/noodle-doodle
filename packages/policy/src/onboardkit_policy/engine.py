"""decide(): the only producer of Decision (ADR-0001, ADR-0002). Pure and order-independent.

Precedence is most-restrictive-wins over every finding. Automation declines only on a legal
prohibition (strong sanctions match with a secondary attribute match; confirmed prohibited
industry). Every failure, error, missing result or inconsistency fails closed to T3.
"""

from __future__ import annotations

from collections.abc import Sequence

from .bundle import Bundle, canonical_json, sha256_hex
from .models import CheckResult, Decision, EffectivePolicy, Money, Signal, Tier
from .packs import GlobalPolicy

LOW_CONFIDENCE_SIGNAL = "industry_low_confidence"
UNCORROBORATED_INDUSTRY = "industry_uncorroborated"
#: Confidence the worker sets when the merchant picked the industry themselves (confirm_and_pin);
#: the intake agent caps model/heuristic confidence below it (onboardkit_agents.intake).
MERCHANT_CHOSEN_CONFIDENCE = 1.0
SANCTIONS_CHECK = "sanctions"

TEMPLATE_FOR_TIER: dict[Tier, str] = {
    Tier.T1_AUTO_APPROVE: "decision.t1_approved",
    Tier.T2_CONDITIONAL: "decision.t2_conditional",
    Tier.T3_REVIEW: "decision.t3_review",
    Tier.DECLINE: "decision.declined_legal",
}

_STATUS_FINDING: dict[str, tuple[Tier, str]] = {
    "pass": (Tier.T1_AUTO_APPROVE, ""),
    "warn": (Tier.T1_AUTO_APPROVE, "check_warn"),
    "review": (Tier.T3_REVIEW, "check_review"),
    "needs_document": (Tier.T3_REVIEW, "check_needs_document"),
    "fail": (Tier.T3_REVIEW, "check_failed"),  # a failed non-legal check is T3, never Decline
    "error": (Tier.T3_REVIEW, "check_error"),
}

Finding = tuple[Tier, str]


def _check_findings(check: CheckResult, pol: GlobalPolicy) -> list[Finding]:
    tier, prefix = _STATUS_FINDING[check.status]
    findings: list[Finding] = [(tier, f"{prefix}:{check.check}")] if prefix else []
    if check.check != SANCTIONS_CHECK or check.status == "error" or check.match_score is None:
        return findings
    score = check.match_score
    if score >= pol.sanctions.auto_decline_min_score and check.secondary_attribute_match is True:
        findings.append((Tier.DECLINE, "sanctions_strong_match"))
    elif score >= pol.sanctions.review_min_score:
        findings.append((Tier.T3_REVIEW, "sanctions_potential_match"))
    return findings


def _signal_findings(
    eff: EffectivePolicy, signals: Sequence[Signal], pol: GlobalPolicy
) -> tuple[int, list[Finding]]:
    codes = {s.code for s in signals}
    if eff.industry_confidence < pol.industry_low_confidence_below:
        codes.add(LOW_CONFIDENCE_SIGNAL)
    points = 0
    findings: list[Finding] = []
    for code in sorted(codes):
        weight = pol.signal_weights.get(code)
        if weight is None:
            findings.append((Tier.T3_REVIEW, f"signal_unrecognized:{code}"))
            continue
        points += weight
        findings.append((Tier.T1_AUTO_APPROVE, f"signal:{code}"))
        if code in pol.force_review_signals:
            findings.append((Tier.T3_REVIEW, f"forced_review:{code}"))
    return points, findings


def _industry_findings(eff: EffectivePolicy, pol: GlobalPolicy) -> list[Finding]:
    findings: list[Finding] = []
    if eff.prohibited:
        confident = eff.industry_confidence >= pol.industry_low_confidence_below
        if eff.industry_confirmed and confident:
            findings.append((Tier.DECLINE, "prohibited_industry"))
        else:
            findings.append((Tier.T3_REVIEW, "prohibited_industry_unconfirmed"))
    if eff.restricted:
        findings.append((Tier.T3_REVIEW, "restricted_industry"))
    # T-L3: an AI-proposed industry next to a restricted one is not trusted for an automated
    # approval unless corroborated. The only corroboration available today is the merchant choosing
    # the industry themselves; web presence is pass/warn and carries no category match yet.
    merchant_chose = eff.industry_confidence >= MERCHANT_CHOSEN_CONFIDENCE
    if eff.industry_id in pol.corroboration_required_industries and not merchant_chose:
        findings.append((Tier.T3_REVIEW, UNCORROBORATED_INDUSTRY))
    return findings


def _threshold_finding(score: int, pol: GlobalPolicy) -> Finding:
    if score <= pol.thresholds.auto_approve_max:
        return Tier.T1_AUTO_APPROVE, "threshold:t1"
    if score <= pol.thresholds.conditional_max:
        return Tier.T2_CONDITIONAL, "threshold:t2"
    return Tier.T3_REVIEW, "threshold:t3"


def inputs_hash(
    eff: EffectivePolicy, checks: Sequence[CheckResult], signals: Sequence[Signal]
) -> str:
    """Order-independent digest of everything decide() reads besides the bundle (FR-3.5 replay)."""
    payload = {
        "eff": eff.model_dump(mode="json"),
        "checks": sorted(canonical_json(c.model_dump(mode="json")) for c in checks),
        "signals": sorted({s.code for s in signals}),
    }
    return sha256_hex(canonical_json(payload))


def decide(
    bundle: Bundle,
    eff: EffectivePolicy,
    checks: Sequence[CheckResult],
    signals: Sequence[Signal],
) -> Decision:
    pol = bundle.policy
    findings: list[Finding] = []
    if eff.bundle_hash != bundle.hash:
        findings.append((Tier.T3_REVIEW, "policy_version_mismatch"))
    if eff.segment_assumed:
        findings.append((Tier.T3_REVIEW, "profile_incomplete:segment"))

    signal_points, signal_findings = _signal_findings(eff, signals, pol)
    findings += signal_findings
    present = {c.check for c in checks}
    findings += [
        (Tier.T3_REVIEW, f"check_missing:{c}") for c in eff.required_checks if c not in present
    ]
    for check in checks:
        findings += _check_findings(check, pol)
    findings += _industry_findings(eff, pol)

    score = eff.base_risk + signal_points
    findings.append(_threshold_finding(score, pol))

    tier = max((t for t, _ in findings), key=lambda t: t.restrictiveness)
    limit: Money | None = None
    if tier is Tier.T1_AUTO_APPROVE:
        limit = Money(amount_minor=eff.limits.tier1_monthly, currency=eff.currency)
    elif tier is Tier.T2_CONDITIONAL:
        limit = Money(amount_minor=eff.limits.tier2_monthly, currency=eff.currency)
    return Decision(
        tier=tier,
        risk_score=score,
        risk_breakdown=eff.risk_breakdown,
        reason_codes=tuple(sorted({r for _, r in findings})),
        legal_prohibition=tier is Tier.DECLINE,
        template_id=TEMPLATE_FOR_TIER[tier],
        monthly_limit=limit,
        conditions=pol.tier2_conditions if tier is Tier.T2_CONDITIONAL else (),
        review_sla_hours=pol.review_sla_hours if tier is Tier.T3_REVIEW else None,
        appeal_sla_business_days=pol.appeal_sla_business_days if tier is Tier.DECLINE else None,
        bundle_hash=bundle.hash,
        bundle_version=bundle.version,
        inputs_hash=inputs_hash(eff, checks, signals),
    )
