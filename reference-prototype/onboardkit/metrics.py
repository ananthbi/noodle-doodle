"""Standard onboarding funnel metrics, computed the same way for every region and industry."""
from __future__ import annotations

from collections import Counter
from statistics import median

from .models import Case, Stage, Tier

APPROVED = {Tier.AUTO_APPROVE, Tier.CONDITIONAL}


def funnel(cases: list[Case]) -> dict:
    n = len(cases)
    confirmed = [c for c in cases if c.stage not in (Stage.CONFIRM, Stage.UNSUPPORTED)]
    decided = [c for c in cases if c.decision]
    approved = [c for c in decided if c.decision.tier in APPROVED]
    live = [c for c in cases if c.stage == Stage.LIVE]
    ttft = [c.flags["minutes_to_first_txn"] for c in live if "minutes_to_first_txn" in c.flags]
    auto = [c for c in decided if c.decision.tier == Tier.AUTO_APPROVE and c.decision.decided_by == "policy_engine"]

    def rate(a, b):
        return round(len(a) / len(b), 3) if b else None

    return {
        "stages": [
            {"stage": "Started", "count": n},
            {"stage": "Profile confirmed", "count": len(confirmed)},
            {"stage": "Checks complete", "count": len(decided)},
            {"stage": "Approved", "count": len(approved)},
            {"stage": "First transaction", "count": len(live)},
        ],
        "auto_approve_rate": rate(auto, decided),
        "activation_rate": rate(live, cases),
        "median_minutes_to_first_txn": round(median(ttft), 2) if ttft else None,
        "in_review": sum(1 for c in cases if c.stage == Stage.IN_REVIEW),
        "unsupported_region": sum(1 for c in cases if c.stage == Stage.UNSUPPORTED),
        "by_industry": dict(Counter(c.profile.industry_id or "?" for c in cases)),
        "by_region": dict(Counter(c.profile.region_id or "unknown" for c in cases)),
    }
