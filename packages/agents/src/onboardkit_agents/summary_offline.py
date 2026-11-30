"""Deterministic reviewer summary: template sentences built only from evidence codes and values.

Used by ``OfflineProvider`` (tests, evals, CI, keyless demos) and as the fallback whenever a model
summary fails validation or every model claim is dropped as unfaithful. Same evidence, same output.
Each sentence restates the facts it cites, so it passes ``onboardkit_agents.faithfulness`` by
construction; the eval suite checks that it keeps doing so.
"""

from __future__ import annotations

from collections.abc import Sequence

from onboardkit_agents.evidence import (
    CheckEvidence,
    ReviewEvidence,
    SignalEvidence,
    canonical_value,
)
from onboardkit_agents.summary import ClaimFact, DraftClaim, FactAttribute, SummaryDraft

INJECTION_SIGNAL = "prompt_injection_suspected"
MAX_CLAIMS = 30
_CHUNK = 10


def _fact(ref: str, attribute: FactAttribute, value: str | int | float | bool) -> ClaimFact:
    return ClaimFact(ref=ref, attribute=attribute, value=canonical_value(value))


def _chunks[T](items: Sequence[T], size: int = _CHUNK) -> list[Sequence[T]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _risk_claims(ev: ReviewEvidence) -> list[DraftClaim]:
    r = ev.risk
    if r is None:
        return []
    out = [
        DraftClaim(
            text=(
                f"The policy engine returned tier {r.tier.value} with risk_score {r.risk_score} "
                f"(auto_approve_max {r.auto_approve_max}, conditional_max {r.conditional_max})."
            ),
            facts=[
                _fact(r.evidence_ref, "tier", r.tier.value),
                _fact(r.evidence_ref, "risk_score", r.risk_score),
            ],
        )
    ]
    if r.reason_codes:
        codes = ", ".join(r.reason_codes)
        if len(codes) <= 420:
            out.append(
                DraftClaim(
                    text=f"Reason codes recorded by the policy engine: {codes}.",
                    facts=[_fact(r.evidence_ref, "reason_codes", codes)],
                )
            )
    for chunk in _chunks(r.items):
        parts = "; ".join(f"{i.code} {i.points} points" for i in chunk)
        out.append(
            DraftClaim(
                text=f"Risk breakdown: {parts}.",
                facts=[_fact(i.evidence_ref, "points", i.points) for i in chunk],
            )
        )
    return out


def _profile_claim(ev: ReviewEvidence) -> DraftClaim:
    p = ev.profile
    ref = p.evidence_ref
    facts: list[ClaimFact] = []
    parts: list[str] = []
    if p.industry_id:
        parts.append(
            f"industry_id {p.industry_id} with industry_confidence "
            f"{canonical_value(p.industry_confidence)} "
            f"(industry_merchant_chosen {canonical_value(p.industry_merchant_chosen)})"
        )
        facts += [
            _fact(ref, "industry_id", p.industry_id),
            _fact(ref, "industry_confidence", p.industry_confidence),
            _fact(ref, "industry_merchant_chosen", p.industry_merchant_chosen),
        ]
    else:
        parts.append("no industry_id")
    if p.segment:
        parts.append(f"segment {p.segment.value}")
        facts.append(_fact(ref, "segment", p.segment.value))
    else:
        parts.append("no segment")
    if p.country:
        parts.append(f"country {p.country}")
        facts.append(_fact(ref, "country", p.country))
    else:
        parts.append("no country")
    if p.channels:
        channels = ", ".join(p.channels)
        parts.append(f"channels {channels}")
        facts.append(_fact(ref, "channels", channels))
    parts.append(f"has_web_url {canonical_value(p.has_web_url)}")
    facts.append(_fact(ref, "has_web_url", p.has_web_url))
    return DraftClaim(text="Confirmed profile: " + "; ".join(parts) + ".", facts=facts)


def _signal_claim(s: SignalEvidence) -> DraftClaim:
    text = f"Signal {s.code} was raised from source_kind {s.source_kind} by detector {s.detector}."
    if s.code == INJECTION_SIGNAL:
        text += (
            " Text planted by a third party can trigger it, so on its own it says nothing about"
            " the merchant's intent; the source excerpt is in the evidence pack."
        )
    return DraftClaim(
        text=text,
        facts=[
            _fact(s.evidence_ref, "code", s.code),
            _fact(s.evidence_ref, "source_kind", s.source_kind),
        ],
    )


def _check_claim(c: CheckEvidence) -> DraftClaim:
    facts = [_fact(c.evidence_ref, "status", c.status)]
    details: list[str] = []
    for attr in ("provider", "reason_code", "error_code", "category_match"):
        value = getattr(c, attr)
        if value is not None:
            details.append(f"{attr} {value}")
    if c.match_score is not None:
        details.append(f"match_score {canonical_value(c.match_score)}")
        facts.append(_fact(c.evidence_ref, "match_score", c.match_score))
    if c.secondary_attribute_match is not None:
        details.append(f"secondary_attribute_match {canonical_value(c.secondary_attribute_match)}")
        facts.append(
            _fact(c.evidence_ref, "secondary_attribute_match", c.secondary_attribute_match)
        )
    suffix = f" ({', '.join(details)})" if details else ""
    return DraftClaim(text=f"Check {c.check} has status {c.status}{suffix}.", facts=facts)


def _check_claims(ev: ReviewEvidence) -> list[DraftClaim]:
    passed = [c for c in ev.checks if c.status == "pass" and c.match_score is None]
    others = [c for c in ev.checks if c not in passed]
    out = [_check_claim(c) for c in others]
    for chunk in _chunks(passed):
        names = ", ".join(c.check for c in chunk)
        out.append(
            DraftClaim(
                text=f"Checks with status pass: {names}.",
                facts=[_fact(c.evidence_ref, "status", "pass") for c in chunk],
            )
        )
    return out


def _policy_claims(ev: ReviewEvidence) -> list[DraftClaim]:
    pol = ev.policy
    if pol is None:
        return []
    out = [
        DraftClaim(
            text=f"Evaluated against the pinned bundle_version {pol.bundle_version}.",
            facts=[_fact(pol.evidence_ref, "bundle_version", pol.bundle_version)],
        )
    ]
    present = {c.check for c in ev.checks}
    missing = [c for c in pol.required_checks if c not in present]
    if missing:
        out.append(
            DraftClaim(
                text=(
                    f"Required checks with no result in the evidence: {', '.join(missing)} "
                    f"(required_checks: {', '.join(pol.required_checks)})."
                ),
                facts=[_fact(pol.evidence_ref, "required_checks", ", ".join(pol.required_checks))],
            )
        )
    return out


def summarize_evidence(evidence: ReviewEvidence) -> SummaryDraft:
    """Deterministic, faithful-by-construction summary of ``evidence``.

    Order: engine result, signals (injection first), non-passing checks, passing checks, profile,
    policy version. Never advice: the analyst decides.
    """
    signals = sorted(evidence.signals, key=lambda s: (s.code != INJECTION_SIGNAL, s.evidence_ref))
    claims = [
        *_risk_claims(evidence),
        *(_signal_claim(s) for s in signals),
        *_check_claims(evidence),
        _profile_claim(evidence),
        *_policy_claims(evidence),
    ]
    return SummaryDraft(claims=claims[:MAX_CLAIMS])
