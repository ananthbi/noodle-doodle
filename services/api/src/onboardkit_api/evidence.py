"""The analyst evidence pack (openapi `ReviewCaseEvidence`, FR-4.2) and queue item views.

Allowlist projections only. Personal data stays masked: business facts, vendor references and
tokens' existence, never revealed vault values. Attacker-controlled text (website excerpts) is
returned as an `UntrustedExcerpt` for inert, fenced rendering (J3). Every item carries a unique
`evidence_ref`; reviewer-summary claims whose citations do not resolve are dropped.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, Final

from onboardkit_api.projection import rfc3339
from onboardkit_api.review_records import (
    AnalystDecisionRecord,
    AppealRecord,
    AuditRecord,
    CheckDetail,
    FullDecision,
    QueueItem,
    SignalRecord,
    StatementRecord,
    SummaryRecord,
)
from onboardkit_api.review_service import engine_decision
from onboardkit_api.store import CaseRecord
from onboardkit_core.evidence_refs import (
    POLICY_REF,
    PROFILE_REF,
    appeal_statement_ref,
    audit_ref,
    check_ref,
    decision_ref,
    risk_ref,
    signal_ref,
)
from onboardkit_policy import (
    Bundle,
    EffectivePolicy,
    PolicyError,
    canonical_json,
    render_condition,
    review_options,
)
from onboardkit_policy.bundle import sha256_hex

DUE_SOON: Final = timedelta(hours=4)
AUDIT_CAP: Final = 100
_MONEY_KEYS: Final = ("amount_minor", "currency")


def _ts(value: datetime | None) -> str | None:
    return rfc3339(value) if value is not None else None


def sla_state(due_at: datetime, now: datetime) -> str:
    if due_at <= now:
        return "breached"
    return "due_soon" if due_at - now <= DUE_SOON else "ok"


def queue_item_view(item: QueueItem, now: datetime, me: str) -> dict[str, Any]:
    return {
        "review_item_id": item.id,
        "case_id": item.case_id,
        "kind": item.kind,
        "appeal_id": item.appeal_id,
        "opened_at": rfc3339(item.opened_at),
        "due_at": rfc3339(item.due_at),
        "age_seconds": max(0, int((now - item.opened_at).total_seconds())),
        "sla_state": sla_state(item.due_at, now),
        "assignee": item.assignee_sub,
        "assigned_to_me": item.assignee_sub == me,
        "assigned_at": _ts(item.assigned_at),
        "industry_id": item.industry_id,
        "region_id": item.region_id,
        "country": item.country,
        "segment": item.segment,
        "tier": "T3_REVIEW" if item.kind == "review" else "DECLINE",
        "reason_codes": list(item.reason_codes)[:50],
        "has_injection_signal": item.has_injection_signal,
    }


def _money(minor: int | None, currency: str | None) -> dict[str, Any] | None:
    return (
        None if minor is None or currency is None else {"amount_minor": minor, "currency": currency}
    )


def _profile(case: CaseRecord, eff: EffectivePolicy | None) -> dict[str, Any]:
    p = case.profile or {}
    confidence = eff.industry_confidence if eff is not None else p.get("industry_confidence", 0.0)
    try:
        confidence = min(1.0, max(0.0, float(confidence)))
    except (TypeError, ValueError):
        confidence = 0.0
    volume = p.get("expected_monthly_volume")
    channels = p.get("channels")
    return {
        "evidence_ref": PROFILE_REF,
        "business_name": p.get("business_name"),
        "description": p.get("description"),
        "industry_id": p.get("industry_id"),
        "industry_confidence": confidence,
        "industry_merchant_chosen": confidence >= 1.0,
        "segment": p.get("segment"),
        "country": p.get("country"),
        "channels": list(channels) if isinstance(channels, list) else [],
        "web_url": p.get("web_url"),
        "expected_monthly_volume": (
            {k: volume[k] for k in _MONEY_KEYS} if isinstance(volume, Mapping) else None
        ),
        "confirmed_revision": case.profile_confirmed_revision,
    }


def _engine_checks(engine: FullDecision | None) -> dict[str, Mapping[str, Any]]:
    raw = engine.inputs.get("checks") if engine is not None else None
    out: dict[str, Mapping[str, Any]] = {}
    for c in raw if isinstance(raw, list) else []:
        if isinstance(c, Mapping) and isinstance(c.get("check"), str):
            out[c["check"]] = c
    return out


def _checks(details: Sequence[CheckDetail], engine: FullDecision | None) -> list[dict[str, Any]]:
    extra = _engine_checks(engine)
    out = []
    for c in details:
        e = extra.get(c.check, {})
        category = e.get("category_match") if c.check == "web_presence" else None
        out.append(
            {
                "evidence_ref": check_ref(c.check),
                "check": c.check,
                "status": c.status,
                "provider": c.provider,
                "vendor_mode": c.vendor_mode,
                "vendor_ref": c.vendor_ref,
                "match_score": c.match_score,
                "secondary_attribute_match": e.get("secondary_attribute_match"),
                "reason_code": e.get("reason_code"),
                "error_code": c.error_code,
                "category_match": category,
                "attempt": c.attempt,
                "started_at": rfc3339(c.started_at),
                "completed_at": _ts(c.completed_at),
            }
        )
    return out


def _signals(signals: Sequence[SignalRecord]) -> list[dict[str, Any]]:
    return [
        {
            "id": s.id,
            "evidence_ref": signal_ref(s.id),
            "code": s.code,
            "source_kind": s.source_kind,
            "source_ref": s.source_ref,
            "source_url": s.source_url,
            "untrusted_excerpt": (
                {
                    "trust": "untrusted",
                    "text": s.excerpt,
                    "truncated": s.excerpt_truncated,
                    "content_sha256": s.content_sha256,
                }
                if s.excerpt
                else None
            ),
            "detector": s.detector[:64],
            "detected_at": rfc3339(s.detected_at),
        }
        for s in signals
    ]


def _risk(engine: FullDecision | None, bundle: Bundle | None) -> dict[str, Any] | None:
    if engine is None:
        return None
    eff = engine.inputs.get("effective_policy")
    items = eff.get("risk_breakdown") if isinstance(eff, Mapping) else None
    th = bundle.policy.thresholds if bundle is not None else None
    return {
        "evidence_ref": risk_ref(engine.id),
        "risk_score": engine.risk_score,
        "tier": engine.tier,
        "items": [
            {"code": str(i.get("code")), "points": int(i.get("points", 0))}
            for i in (items if isinstance(items, list) else [])
            if isinstance(i, Mapping)
        ],
        "reason_codes": list(engine.reason_codes),
        "thresholds": {
            "auto_approve_max": th.auto_approve_max if th else 0,
            "conditional_max": th.conditional_max if th else 0,
        },
    }


def _policy(
    case: CaseRecord, bundle: Bundle | None, item: QueueItem, appeal: AppealRecord | None
) -> dict[str, Any]:
    if bundle is not None:
        sla_hours = bundle.policy.review_sla_hours
        appeal_days = bundle.policy.appeal_sla_business_days
    else:  # pinned bundle unavailable: show what the work item recorded; decisions fail closed
        sla_hours = max(1, int((item.due_at - item.opened_at).total_seconds() // 3600))
        appeal_days = appeal.sla_business_days if appeal is not None else 5
    return {
        "evidence_ref": POLICY_REF,
        "bundle_hash": case.bundle_hash,
        "bundle_version": bundle.version if bundle is not None else case.bundle_version,
        "pinned_at": _ts(case.profile_confirmed_at),
        "required_checks": list(case.required_checks),
        "review_sla_hours": sla_hours,
        "appeal_sla_business_days": appeal_days,
    }


def decision_record(d: FullDecision) -> dict[str, Any]:
    return {
        "id": d.id,
        "evidence_ref": decision_ref(d.id),
        "tier": d.tier,
        "decided_by_kind": d.decided_by_kind,
        "decided_by": d.decided_by,
        "reason_codes": list(d.reason_codes),
        "condition_codes": list(d.condition_codes),
        "monthly_limit": _money(d.monthly_limit_minor, d.currency),
        "legal_prohibition": d.legal_prohibition,
        "template_id": d.template_id,
        "bundle_version": d.bundle_version,
        "supersedes_id": d.supersedes_id,
        "created_at": rfc3339(d.created_at),
    }


def approval_options(bundle: Bundle | None, eff: EffectivePolicy | None) -> dict[str, Any] | None:
    if bundle is None or eff is None:
        return None
    try:
        opts = review_options(bundle, eff)

        def option(c: Any) -> dict[str, Any]:
            return {
                "code": c.code,
                "template_id": c.template_id,
                "text": render_condition(bundle, c),
            }

        mandatory = [option(c) for c in opts.mandatory_conditions]
        optional = [option(c) for c in opts.optional_conditions]
    except PolicyError:
        return None
    rc = opts.reason_codes
    return {
        "tier": "T2_CONDITIONAL",
        "max_monthly_limit": opts.max_monthly_limit.model_dump(mode="json"),
        "mandatory_conditions": mandatory,
        "optional_conditions": optional,
        "reason_codes": {
            "approve": list(rc.approve),
            "decline": list(rc.decline),
            "appeal_uphold": list(rc.appeal_uphold),
            "appeal_overturn": list(rc.appeal_overturn),
        },
        "four_eyes_required_for_decline": opts.four_eyes_required_for_decline,
    }


def appeal_status(
    appeal: AppealRecord, items: Sequence[QueueItem], analyst: Sequence[AnalystDecisionRecord]
) -> tuple[str, str | None, datetime | None]:
    """(open|decided, upheld|overturned|None, decided_at) from the appeal's work item."""
    for a in analyst:
        item = next((i for i in items if i.id == a.review_item_id), None)
        if item is None or item.appeal_id != appeal.id or a.stage != "final":
            continue
        return "decided", "upheld" if a.outcome == "uphold" else "overturned", a.created_at
    return "open", None, None


def _appeal(
    appeal: AppealRecord | None,
    statements: Sequence[StatementRecord],
    items: Sequence[QueueItem],
    analyst: Sequence[AnalystDecisionRecord],
) -> dict[str, Any] | None:
    if appeal is None:
        return None
    status, outcome, decided_at = appeal_status(appeal, items, analyst)
    return {
        "id": appeal.id,
        "status": status,
        "outcome": outcome,
        "appealed_decision_id": appeal.appealed_decision_id,
        "opened_at": rfc3339(appeal.opened_at),
        "due_at": rfc3339(appeal.due_at),
        "statements": [
            {
                "id": s.id,
                "evidence_ref": appeal_statement_ref(s.id),
                "submitted_at": _ts(s.created_at),
                "text": s.body,
            }
            for s in statements[:20]
        ],
        "decided_at": _ts(decided_at),
    }


def _audit(rows: Sequence[AuditRecord], total: int) -> dict[str, Any]:
    return {
        "entries": [
            {
                "seq": r.seq,
                "evidence_ref": audit_ref(r.seq),
                "occurred_at": rfc3339(r.occurred_at),
                "actor_type": r.actor_type,
                "actor_id": r.actor_id[:255],
                "action": r.action[:64],
                "object_type": r.object_type[:64],
                "object_id": r.object_id[:128],
            }
            for r in rows
        ],
        "total": total,
        "truncated": total > len(rows),
    }


def pending_proposal(
    item: QueueItem | None, analyst: Sequence[AnalystDecisionRecord]
) -> AnalystDecisionRecord | None:
    if item is None:
        return None
    answered = {a.proposal_id for a in analyst if a.proposal_id}
    found = [
        a for a in analyst
        if a.review_item_id == item.id and a.stage == "proposed" and a.id not in answered
    ]  # fmt: skip
    return found[-1] if found else None


def _summary(summary: SummaryRecord | None, refs: set[str]) -> dict[str, Any] | None:
    if summary is None:
        return None
    kept, dropped = [], 0
    for claim in summary.claims:  # jsonb rows: shape is not guaranteed
        raw: Any = claim
        cites = raw.get("citations") if isinstance(raw, Mapping) else None
        text = raw.get("text") if isinstance(raw, Mapping) else None
        if (
            isinstance(text, str)
            and isinstance(cites, list)
            and cites
            and all(isinstance(c, str) and c in refs for c in cites)
        ):
            kept.append({"text": text[:500], "citations": list(cites)[:10]})
        else:
            dropped += 1
    return {
        "id": summary.id,
        "advisory": True,
        "generated_at": rfc3339(summary.created_at),
        "generator": summary.generator,
        "model": summary.model,
        "prompt_version": summary.prompt_version,
        "claims": kept[:30],
        "dropped_claims": dropped,
    }


def build_pack(
    *,
    case: CaseRecord,
    item: QueueItem,
    items: Sequence[QueueItem],
    now: datetime,
    me: str,
    bundle: Bundle | None,
    eff: EffectivePolicy | None,
    checks: Sequence[CheckDetail],
    signals: Sequence[SignalRecord],
    decisions: Sequence[FullDecision],
    analyst: Sequence[AnalystDecisionRecord],
    appeal: AppealRecord | None,
    statements: Sequence[StatementRecord],
    audit: tuple[Sequence[AuditRecord], int],
    summary: SummaryRecord | None,
) -> dict[str, Any]:
    engine = engine_decision(decisions)
    pack: dict[str, Any] = {
        "case": {
            "id": case.id,
            "status": case.status,
            "created_at": rfc3339(case.created_at),
            "updated_at": rfc3339(case.updated_at),
            "claimed": case.claimed,
            "profile_confirmed_at": _ts(case.profile_confirmed_at),
        },
        "review_item": queue_item_view(item, now, me),
        "profile": _profile(case, eff),
        "checks": _checks(checks, engine),
        "signals": _signals(signals),
        "risk": _risk(engine, bundle),
        "policy": _policy(case, bundle, item, appeal),
        "decisions": [decision_record(d) for d in decisions],
        "approval_options": approval_options(bundle, eff),
        "appeal": _appeal(appeal, statements, items, analyst),
        "audit_trail": _audit(*audit),
    }
    proposal = pending_proposal(item if item.closed_at is None else None, analyst)
    pack["pending_proposal"] = (
        {
            "proposal_id": proposal.id,
            "proposed_by": proposal.analyst_sub,
            "proposed_at": rfc3339(proposal.created_at),
            "outcome": "decline",
            "reason_code": proposal.reason_code,
        }
        if proposal is not None
        else None
    )
    refs = _refs(pack)
    # Digest of the evidence a summary is written from (staleness check, FR-4.4).
    pack["evidence_sha256"] = sha256_hex(
        canonical_json(
            {k: pack[k] for k in ("profile", "checks", "signals", "decisions", "appeal")}
        )
    )
    pack["reviewer_summary"] = _summary(summary, refs)
    return pack


def _refs(pack: Mapping[str, Any]) -> set[str]:
    refs = {POLICY_REF, pack["profile"]["evidence_ref"]}
    refs |= {c["evidence_ref"] for c in pack["checks"]}
    refs |= {s["evidence_ref"] for s in pack["signals"]}
    refs |= {d["evidence_ref"] for d in pack["decisions"]}
    refs |= {e["evidence_ref"] for e in pack["audit_trail"]["entries"]}
    if pack["risk"] is not None:
        refs.add(pack["risk"]["evidence_ref"])
    if pack["appeal"] is not None:
        refs |= {s["evidence_ref"] for s in pack["appeal"]["statements"]}
    return refs
