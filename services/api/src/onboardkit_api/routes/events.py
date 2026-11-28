"""GET /v1/cases/{case_id}/events: the case's SSE stream (see sse.py for the replay algorithm)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from onboardkit_api.deps import get_deps, merchant, request_tenant
from onboardkit_api.routes.cases import owned_case
from onboardkit_api.sse import CaseNotFoundError, case_event_stream, choose_cursor
from onboardkit_api.store import TenantUow

router = APIRouter()


@router.get("/v1/cases/{case_id}/events")
async def stream_case_events(case_id: str, request: Request) -> StreamingResponse:
    deps, principal = get_deps(request), merchant(request)
    tenant_id = request_tenant(request)
    # Ownership is checked before the 200 is committed, so a foreign case still gets a 404 problem.
    async with deps.store.tenant(tenant_id) as uow:
        await owned_case(uow, principal, case_id)
    raw_cursor = choose_cursor(
        request.headers.get("last-event-id"), request.query_params.get("cursor")
    )

    def open_uow() -> AbstractAsyncContextManager[TenantUow]:
        return deps.store.tenant(tenant_id)

    async def frames() -> AsyncIterator[str]:
        try:
            async for frame in case_event_stream(
                case_id=case_id, raw_cursor=raw_cursor, open_uow=open_uow, bus=deps.bus
            ):
                yield frame
        except CaseNotFoundError:
            return

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
