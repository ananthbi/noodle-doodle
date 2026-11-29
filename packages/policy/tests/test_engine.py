"""decide(): every precedence rule and fail-closed path (ADR-0001, ADR-0002)."""

from __future__ import annotations

from typing import Any

import pytest

from onboardkit_policy import Bundle, Money, Segment, Tier, decide, make_bundle, patch_document


def test_weighted_signal_moves_to_t2_with_conditions(f: Any, baseline: Bundle) -> None:
    eff = f.eff()
    d = decide(baseline, eff, f.passing(eff), f.signals("no_web_presence"))
    assert d.tier is Tier.T2_CONDITIONAL
    assert d.risk_score == 35
    assert d.monthly_limit == Money(amount_minor=250_000, currency="USD")
    assert [c.code for c in d.conditions] == ["rolling_reserve", "payout_hold"]
    assert "signal:no_web_presence" in d.reason_codes
    assert d.review_sla_hours is None
    assert d.appeal_sla_business_days is None


def test_high_score_goes_to_t3(f: Any, baseline: Bundle) -> None:
    eff = f.eff(industry_id="travel_ticketing")  # 30 + 10
    d = decide(
        baseline, eff, f.passing(eff), f.signals("no_web_presence", "high_volume_new_merchant")
    )
    assert d.tier is Tier.T3_REVIEW
    assert "threshold:t3" in d.reason_codes
    assert d.monthly_limit is None
    assert d.review_sla_hours == 24


def test_duplicate_signals_count_once(f: Any, baseline: Bundle) -> None:
    eff = f.eff()
    d = decide(baseline, eff, f.passing(eff), f.signals("no_web_presence", "no_web_presence"))
    assert d.risk_score == 35


def test_forced_review_signal(f: Any, baseline: Bundle) -> None:
    eff = f.eff()
    d = decide(baseline, eff, f.passing(eff), f.signals("kyb_name_mismatch"))
    assert d.tier is Tier.T3_REVIEW
    assert "forced_review:kyb_name_mismatch" in d.reason_codes


def test_unknown_signal_fails_closed(f: Any, baseline: Bundle) -> None:
    eff = f.eff()
    d = decide(baseline, eff, f.passing(eff), f.signals("brand_new_signal"))
    assert d.tier is Tier.T3_REVIEW
    assert "signal_unrecognized:brand_new_signal" in d.reason_codes
    assert d.risk_score == 20


def test_low_confidence_is_derived_from_the_pack_threshold(f: Any, baseline: Bundle) -> None:
    eff = f.eff(industry_confidence=0.5)
    d = decide(baseline, eff, f.passing(eff), [])
    assert "signal:industry_low_confidence" in d.reason_codes
    assert d.tier is Tier.T2_CONDITIONAL


def test_missing_required_check_fails_closed(f: Any, baseline: Bundle) -> None:
    eff = f.eff()
    checks = [c for c in f.passing(eff) if c.check != "tax_id"]
    d = decide(baseline, eff, checks, [])
    assert d.tier is Tier.T3_REVIEW
    assert "check_missing:tax_id" in d.reason_codes


@pytest.mark.parametrize(
    ("status", "tier", "reason"),
    [
        ("warn", Tier.T1_AUTO_APPROVE, "check_warn:identity"),
        ("review", Tier.T3_REVIEW, "check_review:identity"),
        ("needs_document", Tier.T3_REVIEW, "check_needs_document:identity"),
        ("fail", Tier.T3_REVIEW, "check_failed:identity"),
        ("error", Tier.T3_REVIEW, "check_error:identity"),
    ],
)
def test_check_status(f: Any, baseline: Bundle, status: str, tier: Tier, reason: str) -> None:
    eff = f.eff()
    d = decide(baseline, eff, f.passing(eff, identity=f.check("identity", status)), [])
    assert d.tier is tier
    assert reason in d.reason_codes
    assert d.legal_prohibition is False


def test_failed_non_legal_check_is_never_a_decline(f: Any, baseline: Bundle) -> None:
    eff = f.eff()
    checks = [f.check(c, "fail") for c in eff.required_checks if c != "sanctions"]
    d = decide(baseline, eff, [*checks, f.check("sanctions")], [])
    assert d.tier is Tier.T3_REVIEW


def test_extra_unrequired_failed_check_still_counts(f: Any, baseline: Bundle) -> None:
    eff = f.eff()
    d = decide(baseline, eff, [*f.passing(eff), f.check("refund_policy", "fail")], [])
    assert d.tier is Tier.T3_REVIEW


@pytest.mark.parametrize(
    ("score", "secondary", "tier", "reason"),
    [
        (0.97, True, Tier.DECLINE, "sanctions_strong_match"),
        (0.95, True, Tier.DECLINE, "sanctions_strong_match"),
        (0.97, False, Tier.T3_REVIEW, "sanctions_potential_match"),
        (0.97, None, Tier.T3_REVIEW, "sanctions_potential_match"),
        (0.80, True, Tier.T3_REVIEW, "sanctions_potential_match"),
        (0.70, False, Tier.T3_REVIEW, "sanctions_potential_match"),
        (0.69, True, Tier.T1_AUTO_APPROVE, "threshold:t1"),
    ],
)
def test_sanctions_protocol(
    f: Any, baseline: Bundle, score: float, secondary: bool | None, tier: Tier, reason: str
) -> None:
    eff = f.eff()
    hit = f.check("sanctions", match_score=score, secondary_attribute_match=secondary)
    d = decide(baseline, eff, f.passing(eff, sanctions=hit), [])
    assert d.tier is tier
    assert reason in d.reason_codes


def test_strong_sanctions_match_declines_with_appeal(f: Any, baseline: Bundle) -> None:
    eff = f.eff()
    hit = f.check("sanctions", "fail", match_score=0.99, secondary_attribute_match=True)
    d = decide(baseline, eff, f.passing(eff, sanctions=hit), [])
    assert d.tier is Tier.DECLINE
    assert d.legal_prohibition is True
    assert d.template_id == "decision.declined_legal"
    assert d.appeal_sla_business_days == 5
    assert d.monthly_limit is None
    assert d.conditions == ()


def test_sanctions_error_never_declines_even_with_a_score(f: Any, baseline: Bundle) -> None:
    eff = f.eff()
    err = f.check("sanctions", "error", match_score=0.99, secondary_attribute_match=True)
    d = decide(baseline, eff, f.passing(eff, sanctions=err), [])
    assert d.tier is Tier.T3_REVIEW
    assert "check_error:sanctions" in d.reason_codes


def test_sanctions_without_score_uses_status_only(f: Any, baseline: Bundle) -> None:
    eff = f.eff()
    d = decide(baseline, eff, f.passing(eff, sanctions=f.check("sanctions", match_score=None)), [])
    assert d.tier is Tier.T1_AUTO_APPROVE


def test_confirmed_prohibited_industry_declines(f: Any, baseline: Bundle) -> None:
    eff = f.eff(industry_id="weapons")
    d = decide(baseline, eff, f.passing(eff), [])
    assert d.tier is Tier.DECLINE
    assert d.legal_prohibition is True
    assert "prohibited_industry" in d.reason_codes


@pytest.mark.parametrize(
    "overrides",
    [{"confirmed": False}, {"industry_confidence": 0.4}],
    ids=["unconfirmed", "low_conf"],
)
def test_unconfirmed_or_low_confidence_prohibited_goes_to_review(
    f: Any, baseline: Bundle, overrides: dict[str, Any]
) -> None:
    eff = f.eff(industry_id="weapons", **overrides)
    d = decide(baseline, eff, f.passing(eff), [])
    assert d.tier is Tier.T3_REVIEW
    assert "prohibited_industry_unconfirmed" in d.reason_codes


def test_restricted_industry_goes_to_review(f: Any, baseline: Bundle) -> None:
    eff = f.eff(industry_id="cbd_nutraceutical")
    d = decide(baseline, eff, f.passing(eff), [])
    assert d.tier is Tier.T3_REVIEW
    assert "restricted_industry" in d.reason_codes


def test_missing_segment_forces_review(f: Any, baseline: Bundle) -> None:
    eff = f.eff(segment=None)
    assert eff.segment is Segment.SMB
    assert eff.segment_assumed
    d = decide(baseline, eff, f.passing(eff), [])
    assert d.tier is Tier.T3_REVIEW
    assert "profile_incomplete:segment" in d.reason_codes


def test_bundle_mismatch_fails_closed(f: Any, baseline: Bundle) -> None:
    other = make_bundle(
        patch_document(baseline.to_document(), {"policy": {"review_sla_hours": 12}})
    )
    eff = f.eff()
    d = decide(other, eff, f.passing(eff), [])
    assert d.tier is Tier.T3_REVIEW
    assert "policy_version_mismatch" in d.reason_codes
    assert d.bundle_hash == other.hash


def test_decision_is_order_independent(f: Any, baseline: Bundle) -> None:
    eff = f.eff()
    checks = f.passing(eff, identity=f.check("identity", "warn"))
    sigs = f.signals("no_web_presence", "high_volume_new_merchant")
    a = decide(baseline, eff, checks, sigs)
    b = decide(baseline, eff, list(reversed(checks)), list(reversed(sigs)))
    assert a == b


# ---------------------------------------------------------------- T-L3 corroboration (decision Q1)


def test_pack_lists_near_restricted_industries(baseline: Bundle) -> None:
    listed = baseline.policy.corroboration_required_industries
    assert listed == ("food_beverage",)
    # Never the J1 industry, and never one that is already restricted or prohibited.
    assert "retail_goods" not in listed
    assert not {"cbd_nutraceutical", "weapons"} & set(listed)


@pytest.mark.parametrize("confidence", [0.6, 0.9, 0.99])
def test_ai_proposed_near_restricted_industry_needs_corroboration(
    f: Any, baseline: Bundle, confidence: float
) -> None:
    """Confirmed unedited (confidence < 1.0): the would-be T1 goes to T3 review."""
    eff = f.eff(industry_id="food_beverage", industry_confidence=confidence)
    d = decide(baseline, eff, f.passing(eff), [])
    assert d.tier is Tier.T3_REVIEW
    assert "industry_uncorroborated" in d.reason_codes
    assert "threshold:t1" in d.reason_codes
    assert d.monthly_limit is None


def test_ai_proposed_near_restricted_industry_cannot_reach_t2_either(
    f: Any, baseline: Bundle
) -> None:
    """Most-restrictive-wins keeps the tier monotone: a T2 score is not more permissive than T1."""
    eff = f.eff(industry_id="food_beverage", industry_confidence=0.9)
    d = decide(baseline, eff, f.passing(eff), f.signals("no_web_presence"))
    assert "threshold:t2" in d.reason_codes
    assert d.tier is Tier.T3_REVIEW


def test_merchant_chosen_near_restricted_industry_is_corroborated(f: Any, baseline: Bundle) -> None:
    eff = f.eff(industry_id="food_beverage", industry_confidence=1.0)
    d = decide(baseline, eff, f.passing(eff), [])
    assert d.tier is Tier.T1_AUTO_APPROVE
    assert "industry_uncorroborated" not in d.reason_codes


def test_unlisted_industry_needs_no_corroboration(f: Any, baseline: Bundle) -> None:
    """The J1 candle maker (retail_goods, AI-proposed, unedited) stays T1."""
    eff = f.eff(industry_id="retail_goods", industry_confidence=0.9)
    d = decide(baseline, eff, f.passing(eff), [])
    assert d.tier is Tier.T1_AUTO_APPROVE
    assert "industry_uncorroborated" not in d.reason_codes
