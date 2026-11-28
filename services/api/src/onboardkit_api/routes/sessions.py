"""POST /v1/sessions: anonymous merchant session -> merchant + case + session JWT; starts the
workflow."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from onboardkit_api.commands import (
    CommandResult,
    public_body,
    publish_events,
    replay_headers,
    run_command,
)
from onboardkit_api.deps import get_deps, request_tenant
from onboardkit_api.http_utils import parse_optional_command
from onboardkit_api.problems import ProblemError
from onboardkit_api.schemas import CreateSessionRequest
from onboardkit_api.store import AuditInput, TenantUow
from onboardkit_api.workflows import WorkflowUnavailableError
from onboardkit_core.auth import mint_session_token
from onboardkit_core.constants import workflow_id_for_case
from onboardkit_core.ids import new_id
from onboardkit_core.log import get_logger

router = APIRouter()
log = get_logger(__name__)

ANONYMOUS_PRINCIPAL = "anonymous"
#: Private flag on the stored idempotency body: the bearer token for this key was released.
TOKEN_ISSUED_MARKER = "_session_token_issued"  # noqa: S105 - a flag name, not a secret


@router.post("/v1/sessions", status_code=201)
async def create_session(request: Request) -> JSONResponse:
    deps = get_deps(request)
    tenant_id = request_tenant(request)
    req, raw = await parse_optional_command(request, CreateSessionRequest)

    async def work(uow: TenantUow) -> CommandResult:
        merchant_id, case_id = new_id("mrc"), new_id("case")
        await uow.create_merchant(merchant_id)
        await uow.create_case(case_id, merchant_id, req.locale, workflow_id_for_case(case_id))
        event = await uow.append_event(
            case_id,
            "case.created",
            {"case_id": case_id, "merchant_id": merchant_id, "origin": "merchant_session"},
        )
        await uow.audit(
            AuditInput("merchant", merchant_id, "case.created", "case", case_id, case_id=case_id)
        )
        # The stored body never holds the bearer token (data-model.md "Idempotency").
        body = {"case_id": case_id, "merchant_id": merchant_id, "event_cursor": str(event.seq)}
        return CommandResult(201, body, events=[event])

    result = await run_command(
        deps,
        request,
        tenant_id=tenant_id,
        principal_key=ANONYMOUS_PRINCIPAL,
        raw_body=raw,
        work=work,
    )
    await publish_events(deps, result.events)
    case_id, merchant_id = str(result.body["case_id"]), str(result.body["merchant_id"])
    try:
        await deps.workflows.start_onboarding(case_id, tenant_id)
    except WorkflowUnavailableError as exc:
        log.warning("workflow.enqueue_failed", case_id=case_id, tenant_id=tenant_id)
        raise ProblemError("dependency_unavailable", headers={"Retry-After": "2"}) from exc

    # The session token is a bearer credential, so it is released at most once per Idempotency-Key.
    # Anyone else who learns the key (logs, proxies, APM) and replays it gets 409, never a token. A
    # replay still heals a failed workflow enqueue, and still gets the token if the first attempt
    # never released one (e.g. it failed with 503 above).
    if result.scope is None:  # pragma: no cover - run_command always sets it
        raise RuntimeError("idempotency scope missing")
    async with deps.store.tenant(tenant_id) as uow:
        first_release = await uow.idem_claim_once(result.scope, TOKEN_ISSUED_MARKER)
    if not first_release:
        log.warning("session.replay_refused", case_id=case_id, tenant_id=tenant_id)
        raise ProblemError("session_already_issued", headers={"Cache-Control": "no-store"})
    issued = mint_session_token(
        deps.settings.secret("session_jwt_secret"),
        merchant_id=merchant_id,
        tenant_id=tenant_id,
        case_id=case_id,
    )
    log.info("session.created", case_id=case_id, tenant_id=tenant_id, outcome="replay"
             if result.replayed else "created")  # fmt: skip
    body = {
        **public_body(result.body),
        "session_token": issued.token,
        "token_type": "Bearer",
        "expires_at": datetime.fromtimestamp(issued.expires_at, UTC)
        .isoformat()
        .replace("+00:00", "Z"),
    }
    return JSONResponse(
        body,
        status_code=result.status,
        headers={"Cache-Control": "no-store", **replay_headers(result)},
    )
