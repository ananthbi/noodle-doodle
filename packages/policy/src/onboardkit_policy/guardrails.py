"""Platform guardrails: compare a composed candidate bundle with the baseline (ADR-0002). Pure.

A violation means the candidate may be more permissive for some merchant. The comparison is
deliberately conservative: it may flag a net-neutral change, but it must never miss a loosening.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING

from .errors import GuardrailViolation
from .models import Condition
from .packs import (
    CheckType,
    CountryBlock,
    GlobalPolicy,
    IndustryPack,
    RegionPack,
    SegmentPack,
    WebCategoryMatch,
)

if TYPE_CHECKING:
    from .bundle import Bundle

Out = list[GuardrailViolation]


def _raised(code: str, path: str, base: float, cand: float, out: Out) -> None:
    if cand > base:
        out.append(GuardrailViolation(code, path))


def _lowered(code: str, path: str, base: float, cand: float, out: Out) -> None:
    if cand < base:
        out.append(GuardrailViolation(code, path))


def _removed(code: str, path: str, base: Iterable[str], cand: Iterable[str], out: Out) -> None:
    for item in sorted(set(base) - set(cand)):
        out.append(GuardrailViolation(code, f"{path}[{item}]"))


def _keyed[T](
    kind: str,
    path: str,
    base: Mapping[str, T],
    cand: Mapping[str, T],
    compare: Callable[[T, T, str, Out], None],
    out: Out,
    *,
    removal_loosens: bool = False,
) -> None:
    for key in sorted(set(cand) - set(base)):
        out.append(GuardrailViolation(f"{kind}_added", f"{path}.{key}"))
    if removal_loosens:
        for key in sorted(set(base) - set(cand)):
            out.append(GuardrailViolation(f"{kind}_removed", f"{path}.{key}"))
    for key in sorted(set(base) & set(cand)):
        compare(base[key], cand[key], f"{path}.{key}", out)


def _conditions(path: str, base: Iterable[Condition], cand: Iterable[Condition], out: Out) -> None:
    by_code = {c.code: c for c in cand}
    for b in base:
        c = by_code.get(b.code)
        if c is None:
            out.append(GuardrailViolation("condition_removed", f"{path}[{b.code}]"))
            continue
        weaker = (
            (c.reserve_percent or 0) < (b.reserve_percent or 0)
            or (c.reserve_days or 0) < (b.reserve_days or 0)
            or (c.payout_hold_business_days or 0) < (b.payout_hold_business_days or 0)
        )
        if weaker:
            out.append(GuardrailViolation("condition_weakened", f"{path}[{b.code}]"))


def _added(code: str, path: str, base: Iterable[str], cand: Iterable[str], out: Out) -> None:
    for item in sorted(set(cand) - set(base)):
        out.append(GuardrailViolation(code, f"{path}[{item}]"))


#: How strict a web_policy_scan outcome is when the policy is missing (higher = stricter).
_WHEN_MISSING_RANK = {"warn": 0, "needs_document": 1, "review": 1}


def _category_match(
    b: WebCategoryMatch | None, c: WebCategoryMatch | None, path: str, out: Out
) -> None:
    """Enabling the web category match turns attacker-controlled site text into corroboration."""
    if c is None or not c.enabled:
        return
    if b is None or not b.enabled:
        out.append(GuardrailViolation("category_match_enabled", f"{path}.enabled"))
        return
    _lowered(
        "category_match_weakened",
        f"{path}.min_distinct_keyword_hits",
        b.min_distinct_keyword_hits,
        c.min_distinct_keyword_hits,
        out,
    )
    for industry, conflicts in sorted(b.conflicting_industries.items()):
        _removed(
            "category_match_conflict_removed",
            f"{path}.conflicting_industries.{industry}",
            conflicts,
            c.conflicting_industries.get(industry, ()),
            out,
        )


def _check_type(b: CheckType, c: CheckType, path: str, out: Out) -> None:
    bs, cs = b.web_policy_scan, c.web_policy_scan
    if bs is None:
        return
    if cs is None:
        out.append(GuardrailViolation("check_type_relaxed", f"{path}.web_policy_scan"))
        return
    p = f"{path}.web_policy_scan"
    _lowered(
        "check_type_relaxed",
        f"{p}.when_missing",
        _WHEN_MISSING_RANK[bs.when_missing],
        _WHEN_MISSING_RANK[cs.when_missing],
        out,
    )
    _lowered("check_type_relaxed", f"{p}.min_term_hits", bs.min_term_hits, cs.min_term_hits, out)
    # More terms or paths make "found" (pass) easier to reach.
    _added("check_type_relaxed", f"{p}.terms", bs.terms, cs.terms, out)
    _added(
        "check_type_relaxed", f"{p}.candidate_paths", bs.candidate_paths, cs.candidate_paths, out
    )


def _m2_policy(b: GlobalPolicy, c: GlobalPolicy, out: Out) -> None:
    p = "policy"
    _category_match(b.web_category_match, c.web_category_match, f"{p}.web_category_match", out)
    for name in sorted(set(b.check_types) & set(c.check_types)):
        _check_type(b.check_types[name], c.check_types[name], f"{p}.check_types.{name}", out)
    if b.review is not None:
        _removed(
            "four_eyes_segment_removed",
            f"{p}.review.four_eyes_decline_segments",
            [s.value for s in b.review.four_eyes_decline_segments],
            [s.value for s in c.review.four_eyes_decline_segments] if c.review else [],
            out,
        )


def _policy(b: GlobalPolicy, c: GlobalPolicy, out: Out) -> None:
    p = "policy"
    _raised(
        "threshold_raised",
        f"{p}.thresholds.auto_approve_max",
        b.thresholds.auto_approve_max,
        c.thresholds.auto_approve_max,
        out,
    )
    _raised(
        "threshold_raised",
        f"{p}.thresholds.conditional_max",
        b.thresholds.conditional_max,
        c.thresholds.conditional_max,
        out,
    )
    for code, weight in sorted(b.signal_weights.items()):
        if code not in c.signal_weights:
            out.append(GuardrailViolation("signal_weight_removed", f"{p}.signal_weights.{code}"))
        else:
            _lowered(
                "signal_weight_lowered",
                f"{p}.signal_weights.{code}",
                weight,
                c.signal_weights[code],
                out,
            )
    # An unknown signal fails closed to T3; giving it a weight can only make outcomes more
    # permissive.
    for code in sorted(set(c.signal_weights) - set(b.signal_weights)):
        out.append(GuardrailViolation("signal_recognized", f"{p}.signal_weights.{code}"))
    _removed(
        "force_review_signal_removed",
        f"{p}.force_review_signals",
        b.force_review_signals,
        c.force_review_signals,
        out,
    )
    # T-L3: dropping an industry from the corroboration list re-enables AI-only auto-approval.
    _removed(
        "corroboration_industry_removed",
        f"{p}.corroboration_required_industries",
        b.corroboration_required_industries,
        c.corroboration_required_industries,
        out,
    )
    _lowered(
        "low_confidence_threshold_lowered",
        f"{p}.industry_low_confidence_below",
        b.industry_low_confidence_below,
        c.industry_low_confidence_below,
        out,
    )
    _raised(
        "sanctions_review_threshold_raised",
        f"{p}.sanctions.review_min_score",
        b.sanctions.review_min_score,
        c.sanctions.review_min_score,
        out,
    )
    # Either direction is a legal-protocol change: raising turns declines into reviews (more
    # permissive in tier order); lowering widens automated declines (ADR-0001 D6).
    if b.sanctions.auto_decline_min_score != c.sanctions.auto_decline_min_score:
        out.append(
            GuardrailViolation(
                "sanctions_auto_decline_changed", f"{p}.sanctions.auto_decline_min_score"
            )
        )
    _conditions(f"{p}.tier2_conditions", b.tier2_conditions, c.tier2_conditions, out)
    _conditions(
        f"{p}.post_review_conditions", b.post_review_conditions, c.post_review_conditions, out
    )
    _raised(
        "appeal_sla_extended",
        f"{p}.appeal_sla_business_days",
        b.appeal_sla_business_days,
        c.appeal_sla_business_days,
        out,
    )
    _m2_policy(b, c, out)


def _country(b: CountryBlock, c: CountryBlock, path: str, out: Out) -> None:
    _lowered("risk_lowered", f"{path}.risk", b.risk, c.risk, out)
    if b.currency != c.currency:
        out.append(GuardrailViolation("currency_changed", f"{path}.currency"))
    _raised(
        "limit_raised",
        f"{path}.limits_minor.tier1_monthly",
        b.limits_minor.tier1_monthly,
        c.limits_minor.tier1_monthly,
        out,
    )
    _raised(
        "limit_raised",
        f"{path}.limits_minor.tier2_monthly",
        b.limits_minor.tier2_monthly,
        c.limits_minor.tier2_monthly,
        out,
    )
    _removed("check_removed", f"{path}.extra_checks", b.extra_checks, c.extra_checks, out)
    for seg, checks in sorted(b.segment_checks.items()):
        _removed(
            "check_removed",
            f"{path}.segment_checks.{seg.value}",
            checks,
            c.segment_checks.get(seg, ()),
            out,
        )
    _removed(
        "prohibited_industry_removed",
        f"{path}.prohibited_industries",
        b.prohibited_industries,
        c.prohibited_industries,
        out,
    )
    _removed(
        "restricted_industry_removed",
        f"{path}.restricted_industries",
        b.restricted_industries,
        c.restricted_industries,
        out,
    )


def _region(b: RegionPack, c: RegionPack, path: str, out: Out) -> None:
    _lowered("risk_lowered", f"{path}.risk", b.risk, c.risk, out)
    _removed("check_removed", f"{path}.base_checks", b.base_checks, c.base_checks, out)
    for seg in sorted(set(c.segment_checks) - set(b.segment_checks)):
        out.append(GuardrailViolation("segment_enabled", f"{path}.segment_checks.{seg.value}"))
    for seg in sorted(set(b.segment_checks) & set(c.segment_checks)):
        _removed(
            "check_removed",
            f"{path}.segment_checks.{seg.value}",
            b.segment_checks[seg],
            c.segment_checks[seg],
            out,
        )
    _removed(
        "prohibited_industry_removed",
        f"{path}.prohibited_industries",
        b.prohibited_industries,
        c.prohibited_industries,
        out,
    )
    _removed(
        "restricted_industry_removed",
        f"{path}.restricted_industries",
        b.restricted_industries,
        c.restricted_industries,
        out,
    )
    _keyed("country", f"{path}.countries", b.countries, c.countries, _country, out)


def _industry(b: IndustryPack, c: IndustryPack, path: str, out: Out) -> None:
    _lowered("risk_lowered", f"{path}.base_risk", b.base_risk, c.base_risk, out)
    if b.prohibited and not c.prohibited:
        out.append(GuardrailViolation("prohibited_industry_removed", f"{path}.prohibited"))
    if b.requires_review and not c.requires_review:
        out.append(GuardrailViolation("restricted_industry_removed", f"{path}.requires_review"))
    _removed("check_removed", f"{path}.extra_checks", b.extra_checks, c.extra_checks, out)
    # A new vendor industry code can corroborate an AI-proposed industry (ADR-0001, T-L3).
    _added("industry_code_added", f"{path}.naics", b.naics or (), c.naics or (), out)
    _added("industry_code_added", f"{path}.mcc", b.mcc, c.mcc, out)


def _segment(b: SegmentPack, c: SegmentPack, path: str, out: Out) -> None:
    _lowered("risk_lowered", f"{path}.risk", b.risk, c.risk, out)
    _raised("limit_raised", f"{path}.limit_multiplier", b.limit_multiplier, c.limit_multiplier, out)


def guardrail_violations(base: Bundle, candidate: Bundle) -> tuple[GuardrailViolation, ...]:
    out: Out = []
    _policy(base.policy, candidate.policy, out)
    _keyed("region", "regions", base.regions, candidate.regions, _region, out)
    # Removing an industry pack sends its merchants to _unknown, which may drop a prohibition.
    _keyed(
        "industry",
        "industries",
        base.industries,
        candidate.industries,
        _industry,
        out,
        removal_loosens=True,
    )
    _keyed("segment", "segments", base.segments, candidate.segments, _segment, out)
    return tuple(out)
