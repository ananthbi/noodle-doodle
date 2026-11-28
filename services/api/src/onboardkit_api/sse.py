"""Case event stream: replay from `case_events`, then live via the event bus, with no gap and no
duplicates (openapi.yaml `streamCaseEvents`).

Algorithm:
1. Subscribe to the live channel FIRST, so nothing published during the replay is missed.
2. Resolve the resume point (Last-Event-ID wins over ?cursor=). A cursor that is not a decimal
seq, or
   is ahead of the case's last seq, yields one `stream.resync` and resumes from the current seq.
3. Replay `seq > cursor` from the table in pages.
4. Wait for a notification (or the keepalive interval); on either, re-read `seq > last` from the
table.
   Delivery is driven by the table, so duplicates/out-of-order notifications are harmless.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from opentelemetry import metrics

from onboardkit_api.eventbus import EventBus
from onboardkit_api.projection import project_stream_event, rfc3339
from onboardkit_api.store import TenantUow

RETRY_MS: Final = 3000
KEEPALIVE_S: Final = 15.0
PAGE_SIZE: Final = 100
_CURSOR_RE: Final = re.compile(r"^[0-9]{1,18}$")

_meter = metrics.get_meter("onboardkit_api")
_sse_events = _meter.create_counter("onboardkit.sse.events_sent")
_sse_resyncs = _meter.create_counter("onboardkit.sse.resyncs")


@dataclass(frozen=True, slots=True)
class ResumePoint:
    after_seq: int
    resync_reason: str | None


def choose_cursor(last_event_id: str | None, cursor_query: str | None) -> str | None:
    """`Last-Event-ID` wins over `?cursor=` when both are present."""
    if last_event_id is not None and last_event_id.strip() != "":
        return last_event_id.strip()
    if cursor_query is not None and cursor_query.strip() != "":
        return cursor_query.strip()
    return None


def resolve_resume(raw: str | None, current_seq: int) -> ResumePoint:
    if raw is None:
        return ResumePoint(0, None)
    if not _CURSOR_RE.fullmatch(raw):
        return ResumePoint(current_seq, "cursor_unknown")
    seq = int(raw)
    if seq > current_seq:
        return ResumePoint(current_seq, "cursor_unknown")
    return ResumePoint(seq, None)


def format_sse(event: dict[str, Any]) -> str:
    data = json.dumps(event, separators=(",", ":"), ensure_ascii=False)
    return f"id: {event['id']}\nevent: {event['type']}\ndata: {data}\n\n"


def resync_event(case_id: str, seq: int, reason: str) -> dict[str, Any]:
    return {
        "id": str(seq),
        "type": "stream.resync",
        "case_id": case_id,
        "occurred_at": rfc3339(datetime.now(UTC)),
        "data": {"reason": reason},
    }


class CaseNotFoundError(Exception):
    pass


async def case_event_stream(
    *,
    case_id: str,
    raw_cursor: str | None,
    open_uow: Callable[[], AbstractAsyncContextManager[TenantUow]],
    bus: EventBus,
    keepalive_s: float = KEEPALIVE_S,
    max_idle_cycles: int | None = None,
) -> AsyncIterator[str]:
    """Yield SSE frames. `max_idle_cycles` bounds the loop for tests (None = until disconnect)."""
    async with bus.subscribe(case_id) as sub:
        async with open_uow() as uow:
            case = await uow.get_case(case_id)
            if case is None:
                raise CaseNotFoundError(case_id)
            resume = resolve_resume(raw_cursor, case.event_seq)
        yield f"retry: {RETRY_MS}\n\n"
        last = resume.after_seq
        if resume.resync_reason is not None:
            _sse_resyncs.add(1)
            yield format_sse(resync_event(case_id, last, resume.resync_reason))

        loop = asyncio.get_running_loop()
        last_write = loop.time()
        idle = 0
        while True:
            delivered = 0
            while True:
                async with open_uow() as uow:
                    page = await uow.events_after(case_id, last, PAGE_SIZE)
                    frames: list[str] = []
                    for record in page:
                        projected = await project_stream_event(uow, record)
                        last = record.seq
                        if projected is not None:
                            frames.append(format_sse(projected))
                for frame in frames:
                    _sse_events.add(1)
                    delivered += 1
                    yield frame
                if len(page) < PAGE_SIZE:
                    break
            if delivered:
                last_write = loop.time()
            seq = await sub.next_seq(keepalive_s)
            if seq is None:
                # Comment frames keep proxies from closing an idle stream; at most one per interval
                # (a polling subscription wakes up more often than that).
                if loop.time() - last_write >= keepalive_s:
                    yield ": keepalive\n\n"
                    last_write = loop.time()
                idle += 1
                if max_idle_cycles is not None and idle >= max_idle_cycles:
                    return
            elif delivered:
                idle = 0
