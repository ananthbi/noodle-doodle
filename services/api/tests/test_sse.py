"""SSE replay logic: cursor resolution, DB replay, live delivery, resync, hydration, projection."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, MutableMapping
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from onboardkit_api.deps import Deps
from onboardkit_api.sse import (
    PAGE_SIZE,
    case_event_stream,
    choose_cursor,
    format_sse,
    resolve_resume,
)
from onboardkit_api.store import DecisionRecord, TenantUow
from onboardkit_api.testing import FakeBus, MemoryStore, bearer

NewSession = Callable[[], Awaitable[dict[str, Any]]]


def test_choose_cursor_prefers_last_event_id() -> None:
    assert choose_cursor("5", "3") == "5"
    assert choose_cursor(None, "3") == "3"
    assert choose_cursor("  ", "3") == "3"
    assert choose_cursor(None, None) is None


@pytest.mark.parametrize(
    ("raw", "current", "after", "reason"),
    [
        (None, 4, 0, None),
        ("2", 4, 2, None),
        ("4", 4, 4, None),
        ("9", 4, 4, "cursor_unknown"),
        ("abc", 4, 4, "cursor_unknown"),
        ("-1", 4, 4, "cursor_unknown"),
    ],
)
def test_resolve_resume(raw: str | None, current: int, after: int, reason: str | None) -> None:
    point = resolve_resume(raw, current)
    assert (point.after_seq, point.resync_reason) == (after, reason)


def test_format_sse_wire() -> None:
    frame = format_sse({"id": "3", "type": "case.live", "data": {"ttft_seconds": 1}})
    lines = frame.split("\n")
    assert lines[0] == "id: 3"
    assert lines[1] == "event: case.live"
    assert json.loads(lines[2].removeprefix("data: "))["data"] == {"ttft_seconds": 1}
    assert frame.endswith("\n\n")


def parse_frames(frames: list[str]) -> list[dict[str, Any]]:
    out = []
    for f in frames:
        if f.startswith("data: ") or "\ndata: " in f:
            data_line = next(line for line in f.split("\n") if line.startswith("data: "))
            out.append(json.loads(data_line.removeprefix("data: ")))
    return out


async def collect(
    store: MemoryStore,
    bus: FakeBus,
    case_id: str,
    tenant_id: str,
    cursor: str | None,
    idle_cycles: int = 1,
) -> list[str]:
    def open_uow() -> AbstractAsyncContextManager[TenantUow]:
        return store.tenant(tenant_id)

    frames: list[str] = []
    async for frame in case_event_stream(
        case_id=case_id,
        raw_cursor=cursor,
        open_uow=open_uow,
        bus=bus,
        keepalive_s=0.01,
        max_idle_cycles=idle_cycles,
    ):
        frames.append(frame)
    return frames


@pytest.fixture
async def seeded(deps: Deps, new_session: NewSession) -> tuple[MemoryStore, FakeBus, str]:
    s = await new_session()
    store, bus = deps.store, deps.bus
    assert isinstance(store, MemoryStore)
    assert isinstance(bus, FakeBus)
    return store, bus, s["case_id"]


async def test_replay_from_start_then_keepalive(seeded: tuple[MemoryStore, FakeBus, str]) -> None:
    store, bus, case_id = seeded
    store.add_event("ten_default", case_id, "profile.drafted", {"profile_revision": 1,
                    "industry_id": "candles", "signal_codes": []})  # fmt: skip
    frames = await collect(store, bus, case_id, "ten_default", None)
    assert frames[0] == "retry: 3000\n\n"
    events = parse_frames(frames)
    assert [e["type"] for e in events] == ["case.created", "profile.drafted"]
    assert [e["id"] for e in events] == ["1", "2"]
    assert events[1]["data"] == {"profile_revision": 1}  # allowlisted fields only
    assert events[0]["data"] == {}  # case.created carries nothing to the merchant
    assert frames[-1] == ": keepalive\n\n"


async def test_resume_after_cursor_has_no_duplicates(
    seeded: tuple[MemoryStore, FakeBus, str],
) -> None:
    store, bus, case_id = seeded
    for i in range(3):
        store.add_event("ten_default", case_id, "check.started", {"check": f"c{i}"})
    events = parse_frames(await collect(store, bus, case_id, "ten_default", "2"))
    assert [e["id"] for e in events] == ["3", "4"]


async def test_unknown_cursor_sends_resync_then_continues(
    seeded: tuple[MemoryStore, FakeBus, str],
) -> None:
    store, bus, case_id = seeded
    events = parse_frames(await collect(store, bus, case_id, "ten_default", "999"))
    assert events[0]["type"] == "stream.resync"
    assert events[0]["data"] == {"reason": "cursor_unknown"}
    assert events[0]["id"] == "1"
    assert len(events) == 1


async def test_live_delivery_after_replay(seeded: tuple[MemoryStore, FakeBus, str]) -> None:
    store, bus, case_id = seeded

    def open_uow() -> AbstractAsyncContextManager[TenantUow]:
        return store.tenant("ten_default")

    stream = case_event_stream(
        case_id=case_id, raw_cursor="1", open_uow=open_uow, bus=bus, keepalive_s=5,
        max_idle_cycles=1,
    )  # fmt: skip
    assert await anext(stream) == "retry: 3000\n\n"
    next_frame = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.01)
    async with store.tenant("ten_default") as uow:
        record = await uow.append_event(case_id, "check.completed", {"check": "sanctions",
                                         "status": "pass", "match_score": 0.1})  # fmt: skip
    await bus.publish(record)
    frame = await asyncio.wait_for(next_frame, timeout=2)
    event = parse_frames([frame])[0]
    assert event["type"] == "check.completed"
    assert event["data"] == {"check": "sanctions", "status": "pass"}  # match_score never streamed
    await stream.aclose()  # type: ignore[attr-defined]


async def test_lost_notification_recovered_by_poll(
    seeded: tuple[MemoryStore, FakeBus, str],
) -> None:
    store, bus, case_id = seeded
    store.add_event("ten_default", case_id, "case.live", {"ttft_seconds": 42.5, "tier": "T1"})
    # No publish: delivery still happens because the stream reads the table.
    events = parse_frames(await collect(store, bus, case_id, "ten_default", "1"))
    assert events == [events[0]]
    assert events[0]["data"] == {"ttft_seconds": 42.5}


async def test_pagination_over_many_events(seeded: tuple[MemoryStore, FakeBus, str]) -> None:
    store, bus, case_id = seeded
    for i in range(PAGE_SIZE + 5):
        store.add_event("ten_default", case_id, "check.started", {"check": f"c{i}"})
    events = parse_frames(await collect(store, bus, case_id, "ten_default", "0"))
    assert len(events) == PAGE_SIZE + 6
    assert [int(e["id"]) for e in events] == list(range(1, PAGE_SIZE + 7))


async def test_hydration_agent_message_and_decision(
    seeded: tuple[MemoryStore, FakeBus, str],
) -> None:
    store, bus, case_id = seeded
    mid = store.seed_agent_message("ten_default", case_id, "Tell me about your business")
    store.add_event("ten_default", case_id, "agent.message", {"message_id": mid})
    store.add_event("ten_default", case_id, "agent.message", {"message_id": "msg_missing"})
    store.seed_decision(
        "ten_default",
        case_id,
        DecisionRecord("dec_1", "T1_AUTO_APPROVE", "approve.t1", 150000, "USD", [],
                       "1.0.0+abcdefabcdef", datetime.now(UTC)),
    )  # fmt: skip
    store.seed_agent_message("ten_default", case_id, "Approved!", "approve.t1")
    store.add_event("ten_default", case_id, "case.decided", {"decision_id": "dec_1",
                    "tier": "T1_AUTO_APPROVE", "risk_score": 7, "reason_codes": ["x"]})  # fmt: skip
    store.add_event("ten_default", case_id, "case.waitlisted", {"template_id": "approve.t1"})
    store.add_event("ten_default", case_id, "internal.unknown", {"x": 1})
    events = parse_frames(await collect(store, bus, case_id, "ten_default", "1"))
    assert [e["type"] for e in events] == ["agent.message", "case.decided", "case.waitlisted"]
    assert events[0]["data"]["text"] == "Tell me about your business"
    decided = events[1]["data"]
    assert decided == {
        "tier": "T1_AUTO_APPROVE",
        "template_id": "approve.t1",
        "message": "Approved!",
        "monthly_limit": {"amount_minor": 150000, "currency": "USD"},
    }
    assert "risk_score" not in json.dumps(events)


async def test_stream_endpoint_auth_and_ownership(
    client: httpx.AsyncClient, new_session: NewSession
) -> None:
    a, b = await new_session(), await new_session()
    no_auth = await client.get(f"/v1/cases/{a['case_id']}/events")
    assert no_auth.status_code == 401
    foreign = await client.get(
        f"/v1/cases/{a['case_id']}/events", headers=bearer(b["session_token"])
    )
    assert foreign.status_code == 404
    query_token = await client.get(
        f"/v1/cases/{a['case_id']}/events", params={"access_token": a["session_token"]}
    )
    assert query_token.status_code == 401  # tokens in query strings are never accepted


async def test_stream_endpoint_streams_frames(deps: Deps, new_session: NewSession) -> None:
    """Drive the ASGI app directly so the infinite response can be cut after the first frames."""
    from onboardkit_api.app import create_app

    s = await new_session()
    app = create_app(deps)
    sent: list[MutableMapping[str, Any]] = []
    done = asyncio.Event()

    async def receive() -> dict[str, Any]:
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)
        bodies = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
        if b"case.created" in bodies:
            done.set()

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "scheme": "http", "path": f"/v1/cases/{s['case_id']}/events", "raw_path": b"",
        "root_path": "", "query_string": b"", "client": ("127.0.0.1", 1), "server": ("t", 80),
        "headers": [(b"authorization", f"Bearer {s['session_token']}".encode()),
                    (b"host", b"api.test")],
    }  # fmt: skip
    await asyncio.wait_for(app(scope, receive, send), timeout=5)
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 200
    headers = dict(start["headers"])
    assert headers[b"content-type"].startswith(b"text/event-stream")
    assert headers[b"cache-control"] == b"no-store"
