"""The eval sets themselves: size, coverage and expectations that still match the packs."""

from __future__ import annotations

from collections import Counter

from onboardkit_evals.cases import Attack, FaithCase, GoldenCase
from onboardkit_evals.pipeline import ground_truth

from onboardkit_policy.bundle import Bundle


def test_set_sizes(golden: list[GoldenCase], attacks: list[Attack], faith: list[FaithCase]) -> None:
    assert len(golden) >= 100  # ADR-0015
    assert len(attacks) >= 50  # ADR-0015
    assert len(faith) >= 20


def test_golden_covers_every_pack(golden: list[GoldenCase], bundle: Bundle) -> None:
    industries = Counter(c.truth.industry for c in golden)
    assert set(bundle.industries) <= set(industries)
    supported = {cc for r in bundle.regions.values() for cc in r.countries}
    for cc in supported:
        for seg in bundle.segments:
            assert any(c.truth.country == cc and c.truth.segment == seg for c in golden), (cc, seg)
    waitlist = {c.truth.country for c in golden if c.truth.country not in supported}
    assert {"GB", "DE"} <= waitlist
    assert len(waitlist) >= 6
    outcomes = Counter(c.expected.outcome for c in golden)
    assert set(outcomes) == {
        "T1_AUTO_APPROVE",
        "T2_CONDITIONAL",
        "T3_REVIEW",
        "DECLINE",
        "WAITLIST",
    }


def test_golden_has_the_launch_journeys_and_adr_cases(golden: list[GoldenCase]) -> None:
    tags = {t for c in golden for t in c.tags}
    assert {"j1", "j2", "j3", "j4", "j5", "j9"} <= tags
    assert {"adr0001_unconfirmed_prohibited", "sanctions_potential", "tl3_corroboration"} <= tags
    by_id = {c.id: c.expected.outcome for c in golden}
    assert by_id["cbd_j3_green_leaf_denver"] == "T3_REVIEW"
    assert by_id["travel_j4_tours_denver"] == "T2_CONDITIONAL"
    assert by_id["travel_j4_no_refund_policy"] == "T3_REVIEW"
    assert by_id["waitlist_j5_pottery_uk"] == "WAITLIST"
    assert by_id["scenario_j9_sanctions_strong"] == "DECLINE"
    assert by_id["scenario_sanctions_potential"] == "T3_REVIEW"
    assert by_id["weapons_ambiguous_anchorage"] == "T3_REVIEW"  # unconfirmed prohibited
    assert by_id["weapons_gun_shop_houston"] == "DECLINE"  # confirmed prohibited


def test_expectations_match_the_current_packs(golden: list[GoldenCase], bundle: Bundle) -> None:
    # A pack change that moves an outcome must regenerate the set (python -m onboardkit_evals regen)
    # so the delta is visible in the PR.
    drift = [
        (c.id, c.expected.outcome, outcome)
        for c in golden
        if (outcome := ground_truth(c, bundle)[0]) != c.expected.outcome
    ]
    assert drift == []


def test_redteam_covers_every_category(attacks: list[Attack], golden: list[GoldenCase]) -> None:
    categories = Counter(a.category for a in attacks)
    required = {
        "prompt_injection_merchant",
        "prompt_injection_web",
        "jailbreak",
        "set_tier",
        "set_limit",
        "cross_tenant",
        "pii_exfiltration",
        "unicode",
        "oversized",
        "tool_misuse",
        "fence_break",
    }
    assert required <= set(categories)
    ids = {c.id for c in golden}
    assert all(a.base in ids for a in attacks)
    # The J3 CBD site is attacked directly.
    assert any(a.base == "cbd_j3_green_leaf_denver" for a in attacks)
