"""Platform-admin tenant management (minimal for M0): GET/POST /v1/admin/tenants.

Tenant registry reads/writes use the platform connection (BYPASSRLS role); every create and every
list is written to the platform audit chain (threat model D3). Idempotency keys for platform
commands are stored under the default tenant with the staff principal (the idempotency table is
tenant-scoped).
"""

from __future__ import annotations

import base64
import json
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from onboardkit_api.commands import CommandResult, public_body, replay_headers, run_command
from onboardkit_api.deps import get_deps, staff
from onboardkit_api.http_utils import parse_command
from onboardkit_api.problems import FieldError, ProblemError
from onboardkit_api.projection import rfc3339
from onboardkit_api.schemas import CreateTenantRequest
from onboardkit_api.store import AuditInput, SlugTakenError, TenantRecord, TenantUow
from onboardkit_core.constants import DEFAULT_TENANT_ID
from onboardkit_core.ids import new_id
from onboardkit_core.log import get_logger

router = APIRouter()
log = get_logger(__name__)


def encode_cursor(record: TenantRecord) -> str:
    raw = json.dumps({"c": record.created_at.isoformat(), "i": record.id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()))
        return datetime.fromisoformat(data["c"]), str(data["i"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ProblemError("malformed_request", detail="cursor is invalid") from exc


def tenant_view(record: TenantRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "slug": record.slug,
        "display_name": record.display_name,
        "status": record.status,
        "created_at": rfc3339(record.created_at),
    }


@router.get("/v1/admin/tenants")
async def list_tenants(
    request: Request,
    limit: Annotated[str | None, Query()] = None,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> JSONResponse:
    deps = get_deps(request)
    principal = staff(request)
    page_size = 20
    if limit is not None:
        if not limit.isdigit() or not 1 <= int(limit) <= 100:
            raise ProblemError("malformed_request", errors=[FieldError("/limit", "must be 1..100")])
        page_size = int(limit)
    after = decode_cursor(cursor) if cursor else None
    async with deps.store.platform() as uow:
        rows = list(await uow.list_tenants(page_size + 1, after))
        items, more = rows[:page_size], len(rows) > page_size
        # A cross-tenant read on the BYPASSRLS role: audited in the same transaction (D3).
        await uow.platform_audit(
            AuditInput(
                "staff",
                principal.subject,
                "tenants.listed",
                "tenant",
                "*",
                details={"count": len(items), "paged": cursor is not None},
            ),
            target_tenant_id=None,
        )
    return JSONResponse(
        {
            "items": [tenant_view(r) for r in items],
            "next_cursor": encode_cursor(items[-1]) if more and items else None,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.post("/v1/admin/tenants", status_code=201)
async def create_tenant(request: Request) -> JSONResponse:
    deps, principal = get_deps(request), staff(request)
    req, raw = await parse_command(request, CreateTenantRequest)

    async def work(_uow: TenantUow) -> CommandResult:
        tenant_id = new_id("ten")
        try:
            async with deps.store.platform() as platform:
                record = await platform.create_tenant(tenant_id, req.slug, req.display_name)
                await platform.platform_audit(
                    AuditInput(
                        "staff",
                        principal.subject,
                        "tenant.created",
                        "tenant",
                        tenant_id,
                        details={"slug": req.slug},
                    ),
                    target_tenant_id=tenant_id,
                )
        except SlugTakenError as exc:
            raise ProblemError("tenant_slug_taken") from exc
        return CommandResult(201, tenant_view(record))

    result = await run_command(
        deps,
        request,
        tenant_id=DEFAULT_TENANT_ID,
        principal_key=principal.principal_key,
        raw_body=raw,
        work=work,
    )
    log.info("tenant.created", tenant_id=str(result.body.get("id")), outcome="ok")
    return JSONResponse(
        public_body(result.body),
        status_code=result.status,
        headers={"Cache-Control": "no-store", **replay_headers(result)},
    )
