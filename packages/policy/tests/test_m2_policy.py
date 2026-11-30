"""M2 policy additions: vendor industry-code corroboration, web category match (disabled), analyst
review bounds, M2 validator rules and loosening guardrails. Synthetic data only."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

import pytest

from onboardkit_policy import (
    Bundle,
    CheckResult,
    DecisionOutsidePolicyError,
    IndustryCode,
    Money,
    PackValidationError,
    PolicyError,
    Tier,
    check_approval,
    corroboration,
    decide,
    guardrail_violations,
    industries_for_code,
    inputs_hash,
    make_bundle,
    reason_violations,
    review_options,
)
from onboardkit_policy.bundle import canonical_json, sha256_hex
from onboardkit_policy.models import CheckStatus
from onboardkit_policy.packs import REQUIRED_TEMPLATES, CheckType

Doc = dict[str, Any]
NAICS_RESTAURANT = IndustryCode(scheme="naics", code="722511")


def _with(doc_fn: Callable[[Doc], None], baseline: Bundle) -> Bundle:
    doc = baseline.to_document()
    doc_fn(doc)
    return make_bundle(doc)


def _enable_category_match(doc: Doc) -> None:
    doc["policy"]["web_category_match"]["enabled"] = True


def kyb(status: CheckStatus = "pass", code: IndustryCode | None = NAICS_RESTAURANT) -> CheckResult:
    return CheckResult(
        check="business_registration", status=status, provider="middesk", industry_code=code
    )


# ---------------------------------------------------------------- industry code mapping


@pytest.mark.parametrize(
    ("scheme", "code", "expected"),
    [
        ("naics", "722511", ("food_beverage",)),
        ("naics", "311811", ("food_beverage",)),
        ("naics", "325411", ("cbd_nutraceutical",)),
        ("naics", "513210", ("saas_software",)),
        ("naics", "111110", ()),
        ("mcc", "5812", ("food_beverage",)),
        ("mcc", "0001", ()),
    ],
)
def test_industries_for_code(baseline: Bundle, scheme: str, code: str, expected: Any) -> None:
    ic = IndustryCode(scheme=scheme, code=code)  # type: ignore[arg-type]
    assert industries_for_code(baseline.industries, ic) == expected


def test_longest_prefix_wins_and_ties_are_ambiguous(baseline: Bundle) -> None:
    def naics(doc: Doc) -> None:
        doc["industries"]["retail_goods"]["naics"] = ["72"]  # broader than food_beverage's 7225
        doc["industries"]["digital_creator"]["naics"] = ["5612"]
        doc["industries"]["professional_services"]["naics"] = ["5613"]

    b = _with(naics, baseline)
    assert industries_for_code(b.industries, NAICS_RESTAURANT) == ("food_beverage",)
    assert industries_for_code(b.industries, IndustryCode(scheme="naics", code="721110")) == (
        "retail_goods",
    )
    # Same prefix length in two industries: returned together, treated as ambiguous.
    doc = b.to_document()
    doc["industries"]["professional_services"]["naics"] = ["5615"]
    doc["industries"]["travel_ticketing"]["naics"] = ["56152"]
    tie = make_bundle(doc)
    doc2 = tie.to_document()
    doc2["industries"]["digital_creator"]["naics"] = ["56153"]
    tied = make_bundle(doc2)
    assert industries_for_code(tied.industries, IndustryCode(scheme="naics", code="561520")) == (
        "travel_ticketing",
    )
    # Bypass the duplicate-prefix validator to exercise a true tie.
    inds = dict(tied.industries)
    inds["digital_creator"] = inds["digital_creator"].model_copy(update={"naics": ("56152",)})
    assert industries_for_code(inds, IndustryCode(scheme="naics", code="561520")) == (
        "digital_creator",
        "travel_ticketing",
    )


# ---------------------------------------------------------------- corroboration in decide()


def test_kyb_industry_code_corroborates_near_restricted_industry(f: Any, baseline: Bundle) -> None:
    eff = f.eff(industry_id="food_beverage", industry_confidence=0.9)
    d = decide(baseline, eff, [*f.passing(eff), kyb()], [])
    assert d.tier is Tier.T1_AUTO_APPROVE
    assert "industry_uncorroborated" not in d.reason_codes
    assert "industry_corroborated:kyb" in d.reason_codes


@pytest.mark.parametrize(
    "check",
    [
        kyb(status="review"),  # a KYB result that did not pass corroborates nothing
        kyb(code=IndustryCode(scheme="naics", code="325411")),  # maps to cbd, not food
        kyb(code=IndustryCode(scheme="naics", code="111110")),  # maps to nothing
        kyb(code=None),
    ],
)
def test_non_matching_kyb_code_does_not_corroborate(
    f: Any, baseline: Bundle, check: CheckResult
) -> None:
    eff = f.eff(industry_id="food_beverage", industry_confidence=0.9)
    d = decide(baseline, eff, [*f.passing(eff), check], [])
    assert d.tier in (Tier.T3_REVIEW, Tier.DECLINE)
    assert "industry_uncorroborated" in d.reason_codes


def test_web_category_match_is_ignored_while_disabled(f: Any, baseline: Bundle) -> None:
    assert baseline.policy.web_category_match is not None
    assert baseline.policy.web_category_match.enabled is False
    eff = f.eff(industry_id="food_beverage", industry_confidence=0.9)
    web = f.check("web_presence", category_match="match")
    d = decide(baseline, eff, f.passing(eff, web_presence=web), [])
    assert "industry_uncorroborated" in d.reason_codes
    conflict = f.check("web_presence", category_match="conflict")
    d2 = decide(baseline, eff, f.passing(eff, web_presence=conflict), [])
    assert "industry_category_conflict" not in d2.reason_codes


def test_web_category_match_when_enabled(f: Any, baseline: Bundle) -> None:
    enabled = _with(_enable_category_match, baseline)
    eff = f.eff(enabled, industry_id="food_beverage", industry_confidence=0.9)
    web = f.check("web_presence", category_match="match")
    d = decide(enabled, eff, f.passing(eff, web_presence=web), [])
    assert d.tier is Tier.T1_AUTO_APPROVE
    assert "industry_corroborated:web" in d.reason_codes
    conflict = f.check("web_presence", category_match="conflict")
    retail = f.eff(enabled, industry_id="retail_goods")
    d2 = decide(enabled, retail, f.passing(retail, web_presence=conflict), [])
    assert d2.tier is Tier.T3_REVIEW
    assert "industry_category_conflict" in d2.reason_codes


def test_corroboration_order(f: Any, baseline: Bundle) -> None:
    pol, inds = baseline.policy, baseline.industries
    chosen = f.eff(industry_id="food_beverage", industry_confidence=1.0)
    assert corroboration(chosen, [], pol, inds) == "merchant"
    ai = f.eff(industry_id="food_beverage", industry_confidence=0.9)
    assert corroboration(ai, [kyb()], pol, inds) == "kyb"
    assert corroboration(ai, [], pol, inds) is None


def test_inputs_hash_is_stable_for_pre_m2_checks(f: Any) -> None:
    """Decisions recorded before category_match/industry_code existed replay to the same hash."""
    eff = f.eff()
    checks = f.passing(eff)
    legacy = {
        "eff": eff.model_dump(mode="json"),
        "checks": sorted(
            canonical_json(c.model_dump(mode="json", exclude={"category_match", "industry_code"}))
            for c in checks
        ),
        "signals": [],
    }
    assert inputs_hash(eff, checks, []) == sha256_hex(canonical_json(legacy))
    assert inputs_hash(eff, [*checks, kyb()], []) != inputs_hash(eff, checks, [])


# ---------------------------------------------------------------- analyst review bounds


def test_review_options_from_pinned_bundle(f: Any, baseline: Bundle) -> None:
    eff = f.eff(industry_id="travel_ticketing", segment="smb")
    opts = review_options(baseline, eff)
    assert opts.max_monthly_limit == Money(amount_minor=eff.limits.tier2_monthly, currency="USD")
    assert [c.code for c in opts.mandatory_conditions] == [
        "approved_after_review",
        "rolling_reserve",
    ]
    assert [c.code for c in opts.optional_conditions] == ["payout_hold"]
    assert opts.four_eyes_required_for_decline is False
    assert opts.max_appeal_statements == 3

    def four_eyes(doc: Doc) -> None:
        doc["policy"]["review"]["four_eyes_decline_segments"] = ["smb"]

    assert review_options(_with(four_eyes, baseline), eff).four_eyes_required_for_decline


def test_review_options_fail_closed_without_review_settings(f: Any, baseline: Bundle) -> None:
    def drop_review(doc: Doc) -> None:
        del doc["policy"]["review"]

    with pytest.raises(PolicyError, match="no review settings"):
        review_options(_with(drop_review, baseline), f.eff())


def test_check_approval_defaults_and_tightening(f: Any, baseline: Bundle) -> None:
    opts = review_options(baseline, f.eff())
    terms = check_approval(
        opts, kind="approve", reason_code="verified_after_review", monthly_limit=None
    )
    assert terms.monthly_limit == opts.max_monthly_limit
    assert [c.code for c in terms.conditions] == ["approved_after_review", "rolling_reserve"]
    lower = Money(amount_minor=1, currency="USD")
    terms = check_approval(
        opts,
        kind="appeal_overturn",
        reason_code="sanctions_false_positive",
        monthly_limit=lower,
        additional_condition_codes=["payout_hold", "rolling_reserve", "payout_hold"],
    )
    assert terms.monthly_limit == lower
    assert [c.code for c in terms.conditions] == [
        "approved_after_review",
        "rolling_reserve",
        "payout_hold",
    ]


def test_check_approval_rejects_anything_outside_the_pinned_bounds(
    f: Any, baseline: Bundle
) -> None:
    opts = review_options(baseline, f.eff())
    too_high = Money(amount_minor=opts.max_monthly_limit.amount_minor + 1, currency="CAD")
    with pytest.raises(DecisionOutsidePolicyError) as err:
        check_approval(
            opts,
            kind="approve",
            reason_code="sanctions_false_positive",  # an overturn code, not an approve code
            monthly_limit=too_high,
            additional_condition_codes=["no_such_condition"],
        )
    assert [v.pointer for v in err.value.violations] == [
        "/reason_code",
        "/monthly_limit/currency",
        "/monthly_limit/amount_minor",
        "/additional_condition_codes/0",
    ]


def test_reason_violations(f: Any, baseline: Bundle) -> None:
    opts = review_options(baseline, f.eff())
    assert reason_violations(opts, "decline", "fraud_indicators") == []
    assert reason_violations(opts, "appeal_uphold", "fraud_indicators")[0].pointer == (
        "/reason_code"
    )


# ---------------------------------------------------------------- templates and validator


def test_m2_templates_are_required() -> None:
    assert REQUIRED_TEMPLATES["decision.declined_after_review"] == "declined"
    assert {REQUIRED_TEMPLATES[t] for t in ("appeal.received", "appeal.upheld")} == {"appeal"}


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda d: d["policy"]["decision_templates"].pop("appeal.upheld"),
            "'appeal.upheld' is missing",
        ),
        (
            lambda d: d["policy"]["web_category_match"].update(
                conflicting_industries={"food_beverage": ["nope"]}
            ),
            "web_category_match: unknown industries",
        ),
        (
            lambda d: d["policy"]["check_types"]["refund_policy"].pop("web_policy_scan"),
            "web_policy_scan parameters are required",
        ),
        (
            lambda d: (
                d["policy"]["review"].update(four_eyes_decline_segments=["enterprise"]),
                d["segments"].pop("enterprise"),
            ),
            "four_eyes_decline_segments: unknown segments",
        ),
        (
            lambda d: d["industries"]["retail_goods"].update(naics=["7225"]),
            "is also in",
        ),
    ],
)
def test_m2_validator_rules(baseline: Bundle, mutate: Callable[[Doc], Any], message: str) -> None:
    doc = baseline.to_document()
    mutate(doc)
    with pytest.raises(PackValidationError, match=message):
        make_bundle(doc)


# ---------------------------------------------------------------- guardrails


def _codes(base: Bundle, cand: Bundle) -> set[str]:
    return {v.code for v in guardrail_violations(base, cand)}


def _scan(doc: Doc) -> Doc:
    scan: Doc = doc["policy"]["check_types"]["refund_policy"]["web_policy_scan"]
    return scan


M2_LOOSENINGS: list[tuple[Callable[[Doc], Any], str, bool]] = [
    (_enable_category_match, "category_match_enabled", False),
    (lambda d: _scan(d).update(when_missing="warn"), "check_type_relaxed", False),
    (lambda d: _scan(d).update(min_term_hits=2), "check_type_relaxed", True),
    (lambda d: _scan(d)["terms"].append("returns"), "check_type_relaxed", False),
    (lambda d: _scan(d)["candidate_paths"].append("/faq"), "check_type_relaxed", False),
    (
        lambda d: d["policy"]["review"].update(four_eyes_decline_segments=["enterprise"]),
        "four_eyes_segment_removed",
        True,
    ),
    (
        lambda d: d["industries"]["retail_goods"].update(naics=["4541"]),
        "industry_code_added",
        False,
    ),
    (lambda d: d["industries"]["retail_goods"]["mcc"].append("5945"), "industry_code_added", False),
]


@pytest.mark.parametrize(("mutate", "code", "reverse"), M2_LOOSENINGS)
def test_m2_loosening_is_flagged(
    baseline: Bundle, mutate: Callable[[Doc], Any], code: str, reverse: bool
) -> None:
    other = _with(mutate, baseline)
    base, cand = (other, baseline) if reverse else (baseline, other)
    assert code in _codes(base, cand)


def test_removing_review_drops_four_eyes(baseline: Bundle) -> None:
    def four_eyes(doc: Doc) -> None:
        doc["policy"]["review"]["four_eyes_decline_segments"] = ["enterprise"]

    def drop_review(doc: Doc) -> None:
        del doc["policy"]["review"]

    assert "four_eyes_segment_removed" in _codes(
        _with(four_eyes, baseline), _with(drop_review, baseline)
    )
    assert _codes(_with(drop_review, baseline), baseline) == set()


def test_weakening_an_enabled_category_match_is_flagged(baseline: Bundle) -> None:
    enabled = _with(_enable_category_match, baseline)

    def weaker(doc: Doc) -> None:
        _enable_category_match(doc)
        doc["policy"]["web_category_match"]["min_distinct_keyword_hits"] = 1
        doc["policy"]["web_category_match"]["conflicting_industries"] = {}

    assert _codes(enabled, _with(weaker, baseline)) == {
        "category_match_weakened",
        "category_match_conflict_removed",
    }
    assert _codes(enabled, enabled) == set()


def test_dropping_scan_parameters_is_flagged(baseline: Bundle) -> None:
    """Unreachable through a validated pack (the validator requires them); guarded anyway."""
    pol = baseline.policy
    no_params = {"refund_policy": CheckType(executor="web_policy_scan", provider="fetcher")}
    cand_doc = baseline.document.model_copy(
        update={"policy": pol.model_copy(update={"check_types": no_params})}
    )
    cand = dataclasses.replace(baseline, document=cand_doc)
    assert "check_type_relaxed" in _codes(baseline, cand)
    assert _codes(cand, baseline) == set()


M2_TIGHTENINGS: list[Callable[[Doc], Any]] = [
    lambda d: _scan(d).update(when_missing="review"),
    lambda d: _scan(d).update(when_unreachable="needs_document"),
    lambda d: _scan(d).update(terms=["refund"]),
    lambda d: d["policy"]["review"].update(four_eyes_decline_segments=["enterprise"]),
    lambda d: d["policy"]["web_category_match"].update(min_distinct_keyword_hits=1),
    lambda d: d["industries"]["food_beverage"].update(naics=["7225"]),
    lambda d: d["policy"]["check_types"].pop("refund_policy"),
    lambda d: d["policy"].pop("web_category_match"),
]


@pytest.mark.parametrize("mutate", M2_TIGHTENINGS)
def test_m2_tightening_is_not_flagged(baseline: Bundle, mutate: Callable[[Doc], Any]) -> None:
    assert _codes(baseline, _with(mutate, baseline)) == set()
