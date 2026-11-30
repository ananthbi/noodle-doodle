"""Shared reviewer/appeal logic: the case's pinned bundle, its effective policy, template copy and
the analyst decision rows (ADR-0001: humans own adverse outcomes; ADR-0002: always the pinned
bundle). No I/O beyond the tenant unit of work; no LLM or vendor call (sync latency budget)."""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Final

from onboardkit_api.review_records import FullDecision, QueueItem
from onboardkit_api.store import CaseRecord, TenantUow
from onboardkit_policy import (
    Bundle,
    Condition,
    EffectivePolicy,
    MerchantProfile,
    PolicyError,
    canonical_json,
    compose,
    make_bundle,
    render_condition,
    render_template,
)
from onboardkit_policy.bundle import sha256_hex
from onboardkit_policy.templates import format_money

_PROFILE_FIELDS: Final = (
    "business_name",
    "description",
    "industry_id",
    "industry_confidence",
    "segment",
    "country",
    "channels",
    "web_url",
    "expected_monthly_volume",
)
#: Merchant-facing template of each analyst outcome (pack decision_templates, FR-1.7).
TEMPLATE_APPROVE: Final = "decision.t2_conditional"
TEMPLATE_DECLINE: Final = "decision.declined_after_review"
TEMPLATE_UPHELD: Final = "appeal.upheld"
TEMPLATE_OVERTURNED: Final = "appeal.overturned"
TEMPLATE_APPEAL_RECEIVED: Final = "appeal.received"
DEFAULT_MAX_APPEAL_STATEMENTS: Final = 3


class BundleCache:
    """Process-local LRU of pinned bundles by (tenant, hash); misses read ``policy_bundles``."""

    def __init__(self, size: int = 64) -> None:
        self._size = size
        self._items: OrderedDict[tuple[str, str], Bundle] = OrderedDict()
        self._lock = threading.Lock()

    async def pinned(self, uow: TenantUow, case: CaseRecord) -> Bundle | None:
        """None when the case has no pin or the stored bundle is missing or fails its hash
        check; callers fail closed (409 ``pinned_bundle_unavailable``)."""
        if case.bundle_hash is None:
            return None
        key = (case.tenant_id, case.bundle_hash)
        with self._lock:
            hit = self._items.get(key)
            if hit is not None:
                self._items.move_to_end(key)
                return hit
        text = await uow.policy_bundle(case.bundle_hash)
        if text is None:
            return None
        try:
            bundle = make_bundle(json.loads(text), tenant_id=case.tenant_id)
        except (ValueError, PolicyError):
            return None
        if bundle.hash != case.bundle_hash:
            return None
        with self._lock:
            self._items[key] = bundle
            while len(self._items) > self._size:
                self._items.popitem(last=False)
        return bundle


BUNDLES = BundleCache()


def engine_decision(decisions: Sequence[FullDecision]) -> FullDecision | None:
    """The latest policy-engine decision (the risk breakdown and effective policy source)."""
    for d in reversed(decisions):
        if d.decided_by_kind == "policy_engine":
            return d
    return None


def effective_policy(
    bundle: Bundle, case: CaseRecord, decisions: Sequence[FullDecision]
) -> EffectivePolicy | None:
    """The effective policy the engine decided with (stored in its inputs), else recomposed from
    the confirmed profile against the pinned bundle."""
    engine = engine_decision(decisions)
    raw = engine.inputs.get("effective_policy") if engine is not None else None
    if isinstance(raw, Mapping):
        try:
            return EffectivePolicy.model_validate(raw)
        except ValueError:
            pass
    if case.profile is None:
        return None
    facts = {k: case.profile[k] for k in _PROFILE_FIELDS if case.profile.get(k) is not None}
    try:
        profile = MerchantProfile.model_validate({**facts, "confirmed": True})
    except ValueError:
        return None
    eff = compose(bundle, profile)
    return eff if isinstance(eff, EffectivePolicy) else None


def conditions_by_code(bundle: Bundle) -> dict[str, Condition]:
    pol = bundle.policy
    return {c.code: c for c in (*pol.tier2_conditions, *pol.post_review_conditions)}


def condition_texts(bundle: Bundle, codes: Sequence[str]) -> dict[str, str]:
    known = conditions_by_code(bundle)
    out: dict[str, str] = {}
    for code in codes:
        cond = known.get(code)
        if cond is not None:
            try:
                out[code] = render_condition(bundle, cond)
            except PolicyError:
                continue
    return out


def render_copy(
    bundle: Bundle, template_id: str, eff: EffectivePolicy | None, limit_minor: int | None = None
) -> str:
    """Merchant copy from the pinned pack template. Unknown variables fail closed to ''."""
    pol = bundle.policy
    variables: dict[str, str | int] = {
        "review_sla_hours": pol.review_sla_hours,
        "appeal_sla_business_days": pol.appeal_sla_business_days,
    }
    if eff is not None:
        variables.update({"currency": eff.currency, "country_name": eff.country_name})
        if limit_minor is not None:
            from onboardkit_policy import Money

            variables["monthly_limit"] = format_money(
                Money(amount_minor=limit_minor, currency=eff.currency)
            )
    try:
        return render_template(bundle, template_id, variables)
    except PolicyError:
        return ""


def analyst_decision_row(
    *,
    case: CaseRecord,
    bundle: Bundle,
    engine: FullDecision | None,
    supersedes: str,
    tier: str,
    template_id: str,
    reason_code: str,
    analyst_sub: str,
    limit_minor: int | None,
    currency: str | None,
    condition_codes: Sequence[str],
    choice: Mapping[str, Any],
    decision_id: str,
    now: datetime,
) -> FullDecision:
    """A ``decisions`` row for a human decision, evaluated against the pinned bundle. Inputs are
    the engine decision's inputs plus the analyst's choice (no note: free text stays out)."""
    inputs: dict[str, Any] = {
        "engine_decision_id": engine.id if engine is not None else None,
        "engine_inputs": dict(engine.inputs) if engine is not None else {},
        "analyst": dict(choice),
    }
    return FullDecision(
        id=decision_id,
        tier=tier,
        risk_score=engine.risk_score if engine is not None else 0,
        reason_codes=[reason_code],
        condition_codes=list(condition_codes),
        monthly_limit_minor=limit_minor,
        currency=currency,
        legal_prohibition=False,
        template_id=template_id,
        bundle_hash=bundle.hash,
        bundle_version=bundle.version,
        decided_by_kind="analyst",
        decided_by=analyst_sub,
        inputs=inputs,
        inputs_sha256=sha256_hex(canonical_json(inputs)),
        supersedes_id=supersedes,
        created_at=now,
    )


def decided_payload(case_id: str, d: FullDecision) -> dict[str, Any]:
    """``com.onboardkit.case.decided.v1`` data for an analyst decision."""
    return {
        "case_id": case_id,
        "decision_id": d.id,
        "tier": d.tier,
        "risk_score": d.risk_score,
        "reason_codes": list(d.reason_codes),
        "monthly_limit": (
            {"amount_minor": d.monthly_limit_minor, "currency": d.currency}
            if d.monthly_limit_minor is not None and d.currency is not None
            else None
        ),
        "condition_codes": list(d.condition_codes),
        "legal_prohibition": d.legal_prohibition,
        "bundle_hash": d.bundle_hash,
        "bundle_version": d.bundle_version,
        "decided_by_kind": "analyst",
    }


def open_item(items: Sequence[QueueItem]) -> QueueItem | None:
    return next((i for i in items if i.closed_at is None), None)
