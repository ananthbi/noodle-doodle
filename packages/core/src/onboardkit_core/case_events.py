"""Append-only case event log + live fan-out over Redis (docs/architecture/data-model.md,
"case_events").

Usage (api and worker):

    async with tenant_session(sm, tenant_id) as s:
        rec = await append_case_event(s, tenant_id=..., case_id=..., type="profile.drafted",
        payload={...})
    await publish_case_event(redis, rec)      # after commit, so subscribers can read the row

`payload` holds ids, codes and numbers only (never message text, profile free text or vendor
payloads).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from opentelemetry import metrics, trace
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from onboardkit_core.constants import case_channel
from onboardkit_core.ids import new_id

_TYPE_RE = re.compile(r"^[a-z]+(\.[a-z_]+)+$")
#: Keys that would indicate free text leaking into the event log.
FORBIDDEN_PAYLOAD_KEYS = frozenset(
    {"text", "body", "description", "business_name", "email", "name"}
)

_tracer = trace.get_tracer("onboardkit_core.case_events")
_events_counter = metrics.get_meter("onboardkit_core").create_counter(
    "onboardkit.case_events.appended", description="Case events appended, by type"
)


class CaseEventPayloadError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class CaseEventRecord:
    tenant_id: str
    case_id: str
    seq: int
    id: str
    type: str
    payload: Mapping[str, Any]
    occurred_at: datetime


def validate_payload(event_type: str, payload: Mapping[str, Any]) -> None:
    """Reject malformed types and payloads carrying free-text keys (defence in depth for no-PII)."""
    if not _TYPE_RE.fullmatch(event_type):
        raise CaseEventPayloadError("invalid event type")

    def walk(value: object) -> None:
        if isinstance(value, Mapping):
            for k, v in value.items():
                if k in FORBIDDEN_PAYLOAD_KEYS:
                    raise CaseEventPayloadError(f"forbidden payload key: {k}")
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    walk(payload)


async def append_case_event(
    session: AsyncSession,
    *,
    tenant_id: str,
    case_id: str,
    type: str,
    payload: Mapping[str, Any],
) -> CaseEventRecord:
    """Allocate the next per-case seq and insert the event, in the caller's transaction."""
    validate_payload(type, payload)
    with _tracer.start_as_current_span("case_events.append", attributes={"event.type": type}):
        seq_row = (
            await session.execute(
                text(
                    "UPDATE cases SET event_seq = event_seq + 1, updated_at = now() "
                    "WHERE id = :cid AND tenant_id = :tid RETURNING event_seq"
                ),
                {"cid": case_id, "tid": tenant_id},
            )
        ).one()
        seq = int(seq_row[0])
        event_id = new_id("evt")
        row = (
            await session.execute(
                text(
                    "INSERT INTO case_events (tenant_id, case_id, seq, id, type, payload) "
                    "VALUES (:tid, :cid, :seq, :id, :type, CAST(:payload AS jsonb)) "
                    "RETURNING occurred_at"
                ),
                {
                    "tid": tenant_id,
                    "cid": case_id,
                    "seq": seq,
                    "id": event_id,
                    "type": type,
                    "payload": json.dumps(dict(payload)),
                },
            )
        ).one()
        _events_counter.add(1, {"event.type": type})
        return CaseEventRecord(tenant_id, case_id, seq, event_id, type, dict(payload), row[0])


class Publisher(Protocol):
    async def publish(self, channel: str, message: str) -> Any: ...


def notification(record: CaseEventRecord) -> str:
    """The Redis message body: ids and the seq only; subscribers read the row from the database."""
    return json.dumps({"case_id": record.case_id, "seq": record.seq}, separators=(",", ":"))


async def publish_case_event(redis: Publisher, record: CaseEventRecord) -> None:
    """Best-effort live notification; SSE clients recover missed notifications from the table."""
    with _tracer.start_as_current_span("case_events.publish"):
        await redis.publish(case_channel(record.case_id), notification(record))
