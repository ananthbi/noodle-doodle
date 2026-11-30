"""Merchant appeal statements (`POST /v1/cases/{case_id}/appeal`) and the merchant `AppealView`.

Balaji 2026-11-30: every decline (automated or analyst) is appealable once; the worker opens the
appeal. A statement needs a claimed session (ADR-0010 N2) and is merchant free text: stored in
`appeal_statements` only, never logged, evented or put in workflow inputs.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from onboardkit_api.commands import CommandResult, publish_events, run_command
from onboardkit_api.deps import get_deps, merchant, request_tenant
from onboardkit_api.evidence import appeal_status
from onboardkit_api.http_utils import parse_command
from onboardkit_api.problems import ProblemError
from onboardkit_api.projection import decision_copy, rfc3339
from onboardkit_api.review_service import (
    BUNDLES,
    DEFAULT_MAX_APPEAL_STATEMENTS,
    TEMPLATE_APPEAL_RECEIVED,
    render_copy,
)
from onboardkit_api.routes.cases import owned_case, respond
from onboardkit_api.schemas import SubmitAppealRequest
from onboardkit_api.store import AuditInput, CaseRecord, TenantUow
from onboardkit_core.ids import new_id

router = APIRouter()


async def appeal_view(uow: TenantUow, case: CaseRecord) -> dict[str, Any] | None:
    """Merchant-facing appeal status; copy comes from pack templates only (no reason codes,
    scores or analyst identity)."""
    appeal = await uow.appeal_for_case(case.id)
    if appeal is None:
        return None
    items = await uow.queue_items_for_case(case.id)
    analyst = await uow.analyst_decisions([i.id for i in items])
    status, outcome, decided_at = appeal_status(appeal, items, analyst)
    submitted = len(await uow.appeal_statements(appeal.id))
    bundle = await BUNDLES.pinned(uow, case)
    review = bundle.policy.review if bundle is not None else None
    max_statements = review.max_appeal_statements if review else DEFAULT_MAX_APPEAL_STATEMENTS
    if outcome is not None:
        template = f"appeal.{outcome}"
    elif submitted:
        template = TEMPLATE_APPEAL_RECEIVED
    else:
        appealed = await uow.decision_by_id(appeal.appealed_decision_id)
        template = appealed.template_id if appealed is not None else "decision.declined_legal"
    message = render_copy(bundle, template, None) if bundle is not None else ""
    if not message:
        message = await decision_copy(uow, case.id, template)
    return {
        "id": appeal.id,
        "status": status,
        "outcome": outcome,
        "opened_at": rfc3339(appeal.opened_at),
        "due_at": rfc3339(appeal.due_at),
        "statements_submitted": submitted,
        "max_statements": max_statements,
        "can_submit": status == "open" and submitted < max_statements and case.claimed,
        "decided_at": rfc3339(decided_at) if decided_at else None,
        "template_id": template,
        "message": message,
    }


@router.post("/v1/cases/{case_id}/appeal", status_code=202)
async def submit_appeal(case_id: str, request: Request) -> JSONResponse:
    deps, principal = get_deps(request), merchant(request)
    req, raw = await parse_command(request, SubmitAppealRequest)

    async def work(uow: TenantUow) -> CommandResult:
        case = await owned_case(uow, principal, case_id, for_update=True)
        if not case.claimed:
            raise ProblemError("claim_required")
        before = await appeal_view(uow, case)
        if before is None:
            raise ProblemError("appeal_not_available")
        if before["status"] != "open":
            raise ProblemError("appeal_closed")
        if before["statements_submitted"] >= before["max_statements"]:
            raise ProblemError("appeal_statement_limit_reached")
        statement_id = new_id("aps")
        await uow.insert_appeal_statement(statement_id, before["id"], req.statement)
        count = before["statements_submitted"] + 1
        bundle = await BUNDLES.pinned(uow, case)
        message_id = new_id("msg")
        copy = render_copy(bundle, TEMPLATE_APPEAL_RECEIVED, None) if bundle is not None else ""
        await uow.insert_agent_message(message_id, case_id, TEMPLATE_APPEAL_RECEIVED, copy)
        events = [
            await uow.append_event(
                case_id,
                "case.appealed",
                {
                    "case_id": case_id,
                    "appeal_id": before["id"],
                    "statement_id": statement_id,
                    "statements_submitted": count,
                },
            ),
        ]
        await uow.audit(
            AuditInput(
                "merchant",
                principal.merchant_id,
                "appeal.statement_received",
                "appeal",
                before["id"],
                case_id=case_id,
                details={"statement_id": statement_id, "statements_submitted": count},
            )
        )
        after = await appeal_view(uow, await owned_case(uow, principal, case_id))
        seq = events[-1].seq
        return CommandResult(202, {"appeal": after, "event_cursor": str(seq)}, events=events)

    result = await run_command(
        deps,
        request,
        tenant_id=request_tenant(request),
        principal_key=principal.principal_key,
        raw_body=raw,
        work=work,
    )
    await publish_events(deps, result.events)
    return respond(result)
