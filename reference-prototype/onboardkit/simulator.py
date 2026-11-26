"""Policy studio simulator: replay a synthetic merchant population through live vs. proposed policy.

Answers the question a risk/growth review actually asks: "If we ship this rule change, what happens
to activation, review workload and expected losses?" before anything reaches production.
Numbers are synthetic and illustrative; in production the population is last quarter's applicants.
"""
from __future__ import annotations

import random
from collections import Counter, defaultdict

from .models import CheckResult, MerchantProfile, Segment, Signal, Tier
from .packs import UNKNOWN_INDUSTRY, PackRegistry
from .policy import decide

SIGNAL_RATES = {"no_web_presence": 0.15, "industry_low_confidence": 0.08, "high_volume_new_merchant": 0.04,
                "kyb_name_mismatch": 0.01, "prompt_injection_suspected": 0.004}
REGION_WEIGHT = {"us": 5.0, "eu": 2.5, "uk": 1.5}
SEGMENT_WEIGHT = {"sole_prop": 0.55, "smb": 0.40, "enterprise": 0.05}


def synth_merchants(region_ids: list[str], industry_ids: list[str], n: int = 5000, seed: int = 7,
                    industry_risk: dict[str, int] | None = None) -> list[dict]:
    rng = random.Random(seed)
    industry_risk = industry_risk or {}
    regions = sorted(region_ids)
    rw = [REGION_WEIGHT.get(r, 1.0) for r in regions]
    inds = sorted(i for i in industry_ids if i != UNKNOWN_INDUSTRY)
    out = []
    for i in range(n):
        ind = UNKNOWN_INDUSTRY if rng.random() < 0.06 else rng.choice(inds)
        signals = [code for code, p in SIGNAL_RATES.items() if rng.random() < p]
        if ind == UNKNOWN_INDUSTRY and "industry_low_confidence" not in signals:
            signals.append("industry_low_confidence")
        bad_p = 0.01 + industry_risk.get(ind, 30) / 400 + (0.08 if "no_web_presence" in signals else 0) \
            + (0.5 if "prompt_injection_suspected" in signals else 0)
        out.append({
            "id": f"syn_{i}", "region_id": rng.choices(regions, rw)[0], "industry_id": ind,
            "segment": rng.choices(list(SEGMENT_WEIGHT), list(SEGMENT_WEIGHT.values()))[0],
            "signals": signals, "sanctions_hit": rng.random() < 0.002, "bad_actor": rng.random() < bad_p,
        })
    return out


def simulate(registry: PackRegistry, merchants: list[dict]) -> dict:
    sim = registry.policy.simulation
    act = sim.get("activation_rate", {})
    tiers: Counter = Counter()
    by_region: dict[str, Counter] = defaultdict(Counter)
    activated = loss = bad_approved = 0.0
    for m in merchants:
        profile = MerchantProfile(industry_id=m["industry_id"], segment=Segment(m["segment"]),
                                  region_id=m["region_id"])
        eff = registry.compose(profile)
        if eff is None:
            tiers["unsupported"] += 1
            by_region[m["region_id"]]["unsupported"] += 1
            continue
        signals = [Signal(code=c, weight=registry.policy.signal_weights.get(c, 0)) for c in m["signals"]]
        checks = [CheckResult(check="sanctions", status="fail", detail="hit")] if m["sanctions_hit"] else []
        tier = decide(registry, eff, checks, signals).tier
        tiers[tier.value] += 1
        by_region[m["region_id"]][tier.value] += 1
        p_active = act.get(tier.value, 0.0)
        activated += p_active
        # Reviewers catch most bad actors; automated tiers don't.
        if m["bad_actor"] and tier in (Tier.AUTO_APPROVE, Tier.CONDITIONAL):
            bad_approved += 1
            loss += sim.get("avg_loss_per_bad_actor_approved", 0) * (0.6 if tier == Tier.CONDITIONAL else 1.0)
        elif m["bad_actor"] and tier == Tier.REVIEW:
            bad_approved += 0.1
            loss += sim.get("avg_loss_per_bad_actor_approved", 0) * 0.1 * 0.6
    n = len(merchants)
    days = sim.get("window_days", 30)
    reviews_per_day = tiers[Tier.REVIEW.value] / days
    return {
        "policy_version": registry.version, "merchants": n,
        "tiers": dict(tiers),
        "auto_approve_rate": round(tiers[Tier.AUTO_APPROVE.value] / n, 4),
        "expected_activated": round(activated),
        "activation_rate": round(activated / n, 4),
        "review_queue_per_day": round(reviews_per_day, 1),
        "analysts_needed": round(reviews_per_day / sim.get("analyst_reviews_per_day", 40), 2),
        "bad_actors_approved": round(bad_approved, 1),
        "expected_loss": round(loss),
        "by_region": {k: dict(v) for k, v in sorted(by_region.items())},
    }


def compare(base: PackRegistry, proposal: PackRegistry, n: int = 5000, seed: int = 7) -> dict:
    regions = sorted(set(base.regions) | set(proposal.regions))
    industries = sorted(set(base.industries) | set(proposal.industries))
    risk = {i.id: i.base_risk for i in {**base.industries, **proposal.industries}.values()}
    population = synth_merchants(regions, industries, n, seed, risk)
    a, b = simulate(base, population), simulate(proposal, population)
    keys = ["auto_approve_rate", "activation_rate", "expected_activated", "review_queue_per_day",
            "analysts_needed", "bad_actors_approved", "expected_loss"]
    return {"baseline": a, "proposal": b,
            "delta": {k: round(b[k] - a[k], 4) for k in keys},
            "summary": _summary(a, b)}


def _summary(a: dict, b: dict) -> str:
    d_act = b["expected_activated"] - a["expected_activated"]
    d_loss = b["expected_loss"] - a["expected_loss"]
    d_q = b["review_queue_per_day"] - a["review_queue_per_day"]
    per = f" (about ${d_loss / d_act:,.0f} of expected loss per extra activated merchant)" if d_act > 0 else ""
    return (f"{d_act:+,} activated merchants, {d_q:+.1f} reviews/day, {d_loss:+,} expected loss "
            f"over the window{per}.")
