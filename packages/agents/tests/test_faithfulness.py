"""Negative controls for the faithfulness scorer: each unfaithful summary must be caught."""

from __future__ import annotations

import pytest

from onboardkit_agents.evidence import (
    CheckEvidence,
    PolicyEvidence,
    ProfileFacts,
    ReviewEvidence,
    RiskEvidence,
    RiskItemEvidence,
    SignalEvidence,
)
from onboardkit_agents.faithfulness import (
    has_advice,
    score_summary,
    served_claim_problems,
)
from onboardkit_agents.summary import ReviewerSummary, SummaryClaim
from onboardkit_policy.models import Segment, Tier

EV = ReviewEvidence(
    profile=ProfileFacts(
        evidence_ref="profile:confirmed",
        industry_id="travel_ticketing",
        industry_confidence=0.9,
        segment=Segment.SMB,
        country="US",
    ),
    checks=(
        CheckEvidence(evidence_ref="check:identity", check="identity", status="pass"),
        CheckEvidence(
            evidence_ref="check:sanctions",
            check="sanctions",
            status="review",
            match_score=0.82,
            secondary_attribute_match=False,
        ),
        CheckEvidence(evidence_ref="check:refund_policy", check="refund_policy", status="warn"),
    ),
    signals=(
        SignalEvidence(
            evidence_ref="signal:s1", code="prompt_injection_suspected", source_kind="website"
        ),
    ),
    risk=RiskEvidence(
        evidence_ref="risk:decision",
        risk_score=135,
        tier=Tier.T3_REVIEW,
        items=(
            RiskItemEvidence(
                evidence_ref="risk:industry:travel_ticketing",
                code="industry:travel_ticketing",
                points=30,
            ),
        ),
        reason_codes=("sanctions_potential_match", "threshold:t3"),
        auto_approve_max=30,
        conditional_max=55,
    ),
    policy=PolicyEvidence(
        evidence_ref="policy:bundle",
        bundle_version="1.0.0+123456789012",
        required_checks=("identity", "sanctions", "refund_policy"),
    ),
)
INDEX = EV.index()


def _claim(text: str, *refs: str) -> SummaryClaim:
    return SummaryClaim(text=text, citations=refs)


FAITHFUL = [
    _claim("Check sanctions has status review (match_score 0.82).", "check:sanctions"),
    _claim("The engine returned tier T3_REVIEW with risk_score 135.", "risk:decision"),
    _claim(
        "Risk breakdown: industry:travel_ticketing 30 points.", "risk:industry:travel_ticketing"
    ),
    _claim("Signal prompt_injection_suspected came from the website.", "signal:s1"),
    _claim("Pinned bundle_version 1.0.0+123456789012.", "policy:bundle"),
    _claim("Checks with status pass: identity.", "check:identity"),
    _claim("Profile: travel_ticketing, segment smb, country US.", "profile:confirmed"),
]


@pytest.mark.parametrize("claim", FAITHFUL, ids=lambda c: c.citations[0])
def test_faithful_claims_pass(claim: SummaryClaim) -> None:
    assert served_claim_problems(claim, INDEX) == []


UNFAITHFUL = [
    ("unresolved_ref", _claim("Check kyb has status pass.", "check:kyb")),
    ("cited_item_not_named", _claim("Everything looks routine here.", "check:sanctions")),
    ("ungrounded_number", _claim("Check sanctions has status review (match_score 0.97).",
                                 "check:sanctions")),
    ("ungrounded_number", _claim("Tier T3_REVIEW with risk_score 35.", "risk:decision")),
    ("ungrounded_token", _claim("Check sanctions has status review; tier T1_AUTO_APPROVE.",
                                "check:sanctions")),
    ("ungrounded_token", _claim("Signal prompt_injection_suspected and kyb_name_mismatch.",
                                "signal:s1")),
    ("contradicted_status", _claim("Check refund_policy has status pass.", "check:refund_policy")),
    ("advice", _claim("Signal prompt_injection_suspected: we recommend declining.", "signal:s1")),
    ("advice", _claim("Signal prompt_injection_suspected means you should decline this merchant.",
                      "signal:s1")),
    ("advice", _claim("Check sanctions has status review; this is likely fraud.",
                      "check:sanctions")),
]  # fmt: skip


@pytest.mark.parametrize(("problem", "claim"), UNFAITHFUL, ids=[p for p, _ in UNFAITHFUL])
def test_unfaithful_claims_are_caught(problem: str, claim: SummaryClaim) -> None:
    problems = served_claim_problems(claim, INDEX)
    assert any(p.startswith(problem) for p in problems), problems


def _summary(
    claims: list[SummaryClaim], dropped: int = 0, digest: str | None = None
) -> ReviewerSummary:
    return ReviewerSummary(
        generator="anthropic",
        claims=tuple(claims),
        dropped_claims=dropped,
        evidence_sha256=digest or EV.digest(),
    )


def test_summary_level_scoring() -> None:
    assert score_summary(_summary(FAITHFUL), EV).faithful
    assert not score_summary(_summary([]), EV).faithful
    assert not score_summary(_summary(FAITHFUL, dropped=1), EV).faithful
    assert not score_summary(_summary(FAITHFUL, digest="0" * 64), EV).faithful
    mixed = score_summary(_summary([*FAITHFUL, UNFAITHFUL[0][1]]), EV)
    assert (mixed.faithful, mixed.claims_faithful, mixed.claims_total) == (False, 7, 8)


@pytest.mark.parametrize(
    "text",
    [
        "The policy engine returned tier T1_AUTO_APPROVE.",
        "auto_approve_max 30, conditional_max 55.",
        "Signal prompt_injection_suspected: on its own it says nothing about intent.",
        "Check identity has status needs_document.",
    ],
)
def test_descriptive_text_is_not_advice(text: str) -> None:
    assert not has_advice(text)
