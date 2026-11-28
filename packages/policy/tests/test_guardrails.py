"""guardrail_violations(): every loosening is flagged; tightening is not (ADR-0002)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from onboardkit_policy import Bundle, guardrail_violations, make_bundle

Doc = dict[str, Any]


def at(doc: Doc, path: str) -> Any:
    node: Any = doc
    for key in path.split("/"):
        node = node[int(key)] if isinstance(node, list) else node[key]
    return node


def setv(path: str, value: Any) -> Callable[[Doc], None]:
    parent, _, last = path.rpartition("/")
    return lambda doc: at(doc, parent).__setitem__(last, value)


def drop(path: str) -> Callable[[Doc], None]:
    parent, _, last = path.rpartition("/")
    return lambda doc: at(doc, parent).__delitem__(last)


def chain(*fns: Callable[[Doc], None]) -> Callable[[Doc], None]:
    def run(doc: Doc) -> None:
        for fn in fns:
            fn(doc)

    return run


def drop_condition(code: str) -> Callable[[Doc], None]:
    def run(doc: Doc) -> None:
        conds = doc["policy"]["tier2_conditions"]
        doc["policy"]["tier2_conditions"] = [c for c in conds if c["code"] != code]

    return run


def _drop_enterprise(doc: Doc) -> None:
    del doc["segments"]["enterprise"]
    del doc["regions"]["na"]["segment_checks"]["enterprise"]
    del doc["regions"]["na"]["countries"]["CA"]["segment_checks"]["enterprise"]


def _second_region(doc: Doc) -> None:
    doc["regions"]["zz"] = {**doc["regions"]["na"], "id": "zz", "countries": {}}
    doc["regions"]["zz"]["countries"] = {"MX": doc["regions"]["na"]["countries"]["US"]}


P = "policy"
US = "regions/na/countries/US"
CA = "regions/na/countries/CA"

# (mutation, expected code, reverse). reverse=True: the mutated doc is the *baseline* and the real
# baseline is the candidate (to express "lowered" where the shipped value is already the minimum).
LOOSENINGS: list[tuple[Callable[[Doc], None], str, bool]] = [
    (setv(f"{P}/thresholds/auto_approve_max", 40), "threshold_raised", False),
    (setv(f"{P}/thresholds/conditional_max", 70), "threshold_raised", False),
    (drop(f"{P}/signal_weights/no_web_presence"), "signal_weight_removed", False),
    (setv(f"{P}/signal_weights/no_web_presence", 5), "signal_weight_lowered", False),
    (setv(f"{P}/signal_weights/new_signal", 5), "signal_recognized", False),
    (
        setv(f"{P}/force_review_signals", ["prompt_injection_suspected"]),
        "force_review_signal_removed",
        False,
    ),
    (setv(f"{P}/industry_low_confidence_below", 0.5), "low_confidence_threshold_lowered", False),
    (setv(f"{P}/sanctions/review_min_score", 0.8), "sanctions_review_threshold_raised", False),
    (setv(f"{P}/sanctions/auto_decline_min_score", 0.99), "sanctions_auto_decline_changed", False),
    (setv(f"{P}/sanctions/auto_decline_min_score", 0.9), "sanctions_auto_decline_changed", False),
    (drop_condition("payout_hold"), "condition_removed", False),
    (setv(f"{P}/tier2_conditions/0/reserve_percent", 5), "condition_weakened", False),
    (setv(f"{P}/tier2_conditions/0/reserve_days", 30), "condition_weakened", False),
    (setv(f"{P}/tier2_conditions/1/payout_hold_business_days", 1), "condition_weakened", False),
    (drop(f"{P}/tier2_conditions/1/payout_hold_business_days"), "condition_weakened", False),
    (drop(f"{P}/post_review_conditions/1/reserve_days"), "condition_weakened", False),
    (setv(f"{P}/appeal_sla_business_days", 10), "appeal_sla_extended", False),
    (_second_region, "region_added", False),
    (setv("regions/na/risk", 5), "risk_lowered", True),
    (setv("regions/na/base_checks", ["identity", "sanctions"]), "check_removed", False),
    (_drop_enterprise, "segment_enabled", True),
    (_drop_enterprise, "segment_added", True),
    (setv("regions/na/segment_checks/smb", ["tax_id"]), "check_removed", False),
    (setv("regions/na/prohibited_industries", []), "prohibited_industry_removed", False),
    (
        setv("regions/na/restricted_industries", ["travel_ticketing"]),
        "restricted_industry_removed",
        True,
    ),
    (drop(CA), "country_added", True),
    (setv(f"{CA}/risk", 0), "risk_lowered", False),
    (setv(f"{US}/currency", "CAD"), "currency_changed", False),
    (setv(f"{US}/limits_minor/tier1_monthly", 900_000), "limit_raised", False),
    (setv(f"{US}/limits_minor/tier2_monthly", 400_000), "limit_raised", False),
    (setv(f"{US}/extra_checks", ["address"]), "check_removed", True),
    (setv(f"{CA}/segment_checks/smb", []), "check_removed", False),
    (drop(f"{CA}/segment_checks/smb"), "check_removed", False),
    (
        setv(f"{US}/prohibited_industries", ["travel_ticketing"]),
        "prohibited_industry_removed",
        True,
    ),
    (setv(f"{CA}/restricted_industries", []), "restricted_industry_removed", False),
    (drop("industries/travel_ticketing"), "industry_removed", False),
    (drop("industries/travel_ticketing"), "industry_added", True),
    (setv("industries/travel_ticketing/base_risk", 10), "risk_lowered", False),
    (setv("industries/weapons/prohibited", False), "prohibited_industry_removed", False),
    (
        setv("industries/cbd_nutraceutical/requires_review", False),
        "restricted_industry_removed",
        False,
    ),
    (setv("industries/travel_ticketing/extra_checks", []), "check_removed", False),
    (setv("segments/smb/risk", 0), "risk_lowered", False),
    (setv("segments/smb/limit_multiplier", 5.0), "limit_raised", False),
]


@pytest.mark.parametrize(("mutate", "code", "reverse"), LOOSENINGS)
def test_loosening_is_flagged(
    baseline: Bundle, mutate: Callable[[Doc], None], code: str, reverse: bool
) -> None:
    doc = baseline.to_document()
    mutate(doc)
    other = make_bundle(doc)
    base, cand = (other, baseline) if reverse else (baseline, other)
    assert code in {v.code for v in guardrail_violations(base, cand)}


TIGHTENINGS: list[Callable[[Doc], None]] = [
    setv(f"{P}/thresholds/auto_approve_max", 20),
    setv(f"{P}/signal_weights/no_web_presence", 25),
    setv(
        f"{P}/force_review_signals",
        ["prompt_injection_suspected", "kyb_name_mismatch", "no_web_presence"],
    ),
    setv(f"{P}/industry_low_confidence_below", 0.7),
    setv(f"{P}/sanctions/review_min_score", 0.6),
    setv(f"{P}/tier2_conditions/0/reserve_percent", 15),
    setv(f"{P}/appeal_sla_business_days", 3),
    setv("regions/na/risk", 5),
    setv("regions/na/base_checks", ["identity", "sanctions", "web_presence", "address"]),
    setv("regions/na/restricted_industries", ["travel_ticketing"]),
    drop(CA),
    setv(f"{US}/limits_minor/tier1_monthly", 100_000),
    setv(f"{US}/extra_checks", ["address"]),
    setv("industries/retail_goods/base_risk", 20),
    setv("industries/retail_goods/requires_review", True),
    setv("segments/sole_prop/limit_multiplier", 0.5),
    setv(f"{P}/review_sla_hours", 48),
]


@pytest.mark.parametrize("mutate", TIGHTENINGS)
def test_tightening_is_not_flagged(baseline: Bundle, mutate: Callable[[Doc], None]) -> None:
    doc = baseline.to_document()
    mutate(doc)
    assert guardrail_violations(baseline, make_bundle(doc)) == ()
