"""Industry corroboration (ADR-0001 corroboration rule, threat model T-L3, decision 2026-11-30).

An AI-proposed industry listed in ``policy.corroboration_required_industries`` needs independent
corroboration before an automated approval. Accepted forms, in order:

1. ``merchant``: the merchant picked the industry themselves (``industry_confidence`` 1.0).
2. ``kyb``: a passing KYB result carries a vendor industry classification (e.g. Middesk NAICS) that
   maps to exactly the confirmed industry through the industry packs' ``naics`` / ``mcc`` lists.
   The vendor's classification comes from registry data, not from the merchant's website.
3. ``web``: the web-presence category match, only when ``policy.web_category_match.enabled``
   (disabled today: the site text is attacker-controlled).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from .models import CheckResult, EffectivePolicy, IndustryCode
from .packs import GlobalPolicy, IndustryPack

#: Confidence the worker sets when the merchant picked the industry themselves (confirm_and_pin);
#: the intake agent caps model/heuristic confidence below it (onboardkit_agents.intake).
MERCHANT_CHOSEN_CONFIDENCE = 1.0

Corroboration = Literal["merchant", "kyb", "web"]


def industries_for_code(
    industries: Mapping[str, IndustryPack], code: IndustryCode
) -> tuple[str, ...]:
    """Industry ids whose pack lists the longest prefix of ``code`` (most specific wins).

    Several industries at the same prefix length are returned together, which callers treat as
    ambiguous (no corroboration). MCC codes are four digits, so a prefix match is an exact match.
    """
    best_len = 0
    best: set[str] = set()
    for ind in industries.values():
        prefixes = ind.naics or () if code.scheme == "naics" else ind.mcc
        for prefix in prefixes:
            if not code.code.startswith(prefix) or len(prefix) < best_len:
                continue
            if len(prefix) > best_len:
                best_len, best = len(prefix), set()
            best.add(ind.id)
    return tuple(sorted(best))


def corroboration(
    eff: EffectivePolicy,
    checks: Sequence[CheckResult],
    pol: GlobalPolicy,
    industries: Mapping[str, IndustryPack],
) -> Corroboration | None:
    """How the confirmed industry is corroborated, or None."""
    if eff.industry_confidence >= MERCHANT_CHOSEN_CONFIDENCE:
        return "merchant"
    for check in checks:
        code = check.industry_code
        if check.status != "pass" or code is None:
            continue
        if industries_for_code(industries, code) == (eff.industry_id,):
            return "kyb"
    if web_category_match_enabled(pol) and any(
        c.check == "web_presence" and c.category_match == "match" for c in checks
    ):
        return "web"
    return None


def web_category_match_enabled(pol: GlobalPolicy) -> bool:
    return pol.web_category_match is not None and pol.web_category_match.enabled
