"""Merchant-facing projections (openapi.yaml `CaseView`, `CaseStreamEvent`).

Both are allowlists: only fields named here leave the API. Risk scores, reason codes, vendor refs
and
vendor payloads are never projected (ADR-0001, openapi.yaml conventions).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final

from onboardkit_api.store import (
    CaseRecord,
    CheckRecord,
    DecisionRecord,
    PaymentRecord,
    TenantUow,
)
from onboardkit_core.case_events import CaseEventRecord

PROFILE_FIELDS: Final = (
    "business_name",
    "description",
    "industry_id",
    "segment",
    "country",
    "channels",
    "web_url",
    "expected_monthly_volume",
)
INTEGRATION_OPTION_FIELDS: Final = ("id", "name", "effort", "time_to_live", "description")

#: Persisted payload key -> SSE `data` key allowlist for events that need no hydration.
STREAM_FIELDS: Final[Mapping[str, tuple[str, ...]]] = {
    "case.created": (),
    "profile.drafted": ("profile_revision",),
    "profile.confirmed": ("profile_revision", "bundle_version", "required_checks"),
    "check.started": ("check",),
    "check.action_required": ("check", "action_url"),
    "check.completed": ("check", "status"),
    "integration.recommended": ("primary_integration_id",),
    "payment.link_created": ("approve_url", "amount"),
    "payment.completed": ("amount",),
    "case.live": ("ttft_seconds",),
    "appeal.opened": ("appeal_id", "due_at"),
}
HYDRATED_TYPES: Final = frozenset(
    {"agent.message", "case.decided", "case.waitlisted", "case.appealed", "appeal.decided"}
)
#: Persisted event type -> SSE type where they differ (the CloudEvent is `case.appealed`).
STREAM_TYPE: Final[Mapping[str, str]] = {"case.appealed": "appeal.statement_received"}


def rfc3339(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _opt_ts(ts: datetime | None) -> str | None:
    return rfc3339(ts) if ts is not None else None


def _money(amount_minor: int | None, currency: str | None) -> dict[str, Any] | None:
    if amount_minor is None or currency is None:
        return None
    return {"amount_minor": amount_minor, "currency": currency}


def project_profile(profile: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if profile is None:
        return None
    view: dict[str, Any] = {k: profile.get(k) for k in PROFILE_FIELDS if k != "channels"}
    channels = profile.get("channels")
    view["channels"] = list(channels) if isinstance(channels, list) else []
    return view


def project_integration(integration: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not integration or not isinstance(integration.get("primary"), Mapping):
        return None

    def option(o: Mapping[str, Any]) -> dict[str, Any]:
        return {k: o.get(k, "") for k in INTEGRATION_OPTION_FIELDS}

    alternatives = integration.get("alternatives") or []
    return {
        "primary": option(integration["primary"]),
        "alternatives": [option(a) for a in alternatives if isinstance(a, Mapping)][:5],
    }


def project_case(
    case: CaseRecord,
    checks: Sequence[CheckRecord],
    decision: DecisionRecord | None,
    decision_message: str | None,
    condition_texts: Mapping[str, str],
    payment: PaymentRecord | None,
) -> dict[str, Any]:
    return {
        "id": case.id,
        "status": case.status,
        "created_at": rfc3339(case.created_at),
        "updated_at": rfc3339(case.updated_at),
        "claimed": case.claimed,
        "profile": project_profile(case.profile),
        "profile_revision": case.profile_revision,
        "profile_confirmed_at": _opt_ts(case.profile_confirmed_at),
        "required_checks": list(case.required_checks),
        "checks": [
            {
                "check": c.check,
                "status": c.status,
                "action_url": c.action_url if c.status == "action_required" else None,
                "completed_at": _opt_ts(c.completed_at),
            }
            for c in checks
        ],
        "decision": (
            {
                "tier": decision.tier,
                "template_id": decision.template_id,
                "message": decision_message or "",
                "monthly_limit": _money(decision.monthly_limit_minor, decision.currency),
                "conditions": [
                    {"code": code, "text": condition_texts.get(code, "")}
                    for code in decision.condition_codes
                ],
                "decided_at": rfc3339(decision.created_at),
                "bundle_version": decision.bundle_version,
            }
            if decision is not None
            else None
        ),
        "integration": project_integration(case.integration),
        "payment": (
            {
                "status": payment.status,
                "approve_url": payment.approve_url if payment.status == "link_created" else None,
                "amount": _money(payment.amount_minor, payment.currency),
                "sandbox": payment.sandbox,
                "completed_at": _opt_ts(payment.completed_at),
            }
            if payment is not None
            else None
        ),
        "live_at": _opt_ts(case.live_at),
        "ttft_seconds": case.ttft_seconds,
        "last_event_cursor": str(case.event_seq),
    }


async def decision_copy(uow: TenantUow, case_id: str, template_id: str) -> str:
    """Decision copy is rendered by the worker from pack templates (FR-1.7) and stored as the agent
    message carrying that template_id; the api never composes copy itself."""
    msg = await uow.latest_agent_message(case_id, template_id)
    return msg.body if msg is not None else ""


async def project_stream_event(uow: TenantUow, record: CaseEventRecord) -> dict[str, Any] | None:
    """SSE `CaseStreamEvent` for a persisted event, or None to skip it (unknown type, or hydration
    data missing). Skipped events still advance the cursor."""
    payload = record.payload
    data: dict[str, Any]
    if record.type in STREAM_FIELDS:
        data = {k: payload[k] for k in STREAM_FIELDS[record.type] if k in payload}
    elif record.type == "agent.message":
        message_id = payload.get("message_id")
        if not isinstance(message_id, str):
            return None
        found = await uow.messages_by_ids(record.case_id, [message_id])
        message = found.get(message_id)
        if message is None or message.role != "agent":
            return None
        data = {
            "message_id": message_id,
            "text": message.body,
            "template_id": payload.get("template_id") or message.template_id,
        }
    elif record.type == "case.decided":
        decision_id = payload.get("decision_id")
        decision = await uow.decision_by_id(decision_id) if isinstance(decision_id, str) else None
        if decision is None:
            return None
        data = {
            "tier": decision.tier,
            "template_id": decision.template_id,
            "message": await decision_copy(uow, record.case_id, decision.template_id),
            "monthly_limit": _money(decision.monthly_limit_minor, decision.currency),
        }
    elif record.type == "case.waitlisted":
        template_id = payload.get("template_id")
        if not isinstance(template_id, str):
            return None
        data = {
            "template_id": template_id,
            "message": await decision_copy(uow, record.case_id, template_id),
        }
    elif record.type == "case.appealed":
        appeal_id, count = payload.get("appeal_id"), payload.get("statements_submitted")
        if not isinstance(appeal_id, str) or not isinstance(count, int):
            return None
        data = {
            "appeal_id": appeal_id,
            "statements_submitted": count,
            "template_id": "appeal.received",
            "message": await decision_copy(uow, record.case_id, "appeal.received"),
        }
    elif record.type == "appeal.decided":
        appeal_id, outcome = payload.get("appeal_id"), payload.get("outcome")
        if not isinstance(appeal_id, str) or outcome not in ("upheld", "overturned"):
            return None
        template_id = f"appeal.{outcome}"
        data = {
            "appeal_id": appeal_id,
            "outcome": outcome,
            "template_id": template_id,
            "message": await decision_copy(uow, record.case_id, template_id),
        }
    else:
        return None
    return {
        "id": str(record.seq),
        "type": STREAM_TYPE.get(record.type, record.type),
        "case_id": record.case_id,
        "occurred_at": rfc3339(record.occurred_at),
        "data": data,
    }
