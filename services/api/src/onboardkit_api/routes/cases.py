"""Merchant case commands and view: messages, confirm, claim, get case.

Every handler re-checks object ownership (case.merchant_id == token sub) on top of the middleware's
case-id check and RLS, and answers 404 for anything not visible to the caller.
"""

from __future__ import annotations

from typing import Any, Final

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from onboardkit_api.commands import CommandResult, public_body, replay_headers, run_command
from onboardkit_api.deps import Deps, get_deps, merchant, request_tenant
from onboardkit_api.http_utils import parse_command
from onboardkit_api.problems import FieldError, ProblemError
from onboardkit_api.projection import decision_copy, project_case
from onboardkit_api.review_service import BUNDLES, condition_texts
from onboardkit_api.schemas import ClaimRequest, ConfirmProfileRequest, PostMessageRequest
from onboardkit_api.store import AuditInput, CaseRecord, TenantUow
from onboardkit_api.vault_client import VaultUnavailableError
from onboardkit_api.workflows import WorkflowUnavailableError
from onboardkit_core.auth import MerchantPrincipal
from onboardkit_core.constants import TOPIC_MERCHANT_CONFIRMED, TOPIC_MERCHANT_MESSAGE
from onboardkit_core.ids import new_id
from onboardkit_core.log import get_logger

router = APIRouter()
log = get_logger(__name__)

MESSAGE_STATUSES: Final = frozenset({"intake", "awaiting_confirmation"})


async def owned_case(
    uow: TenantUow, principal: MerchantPrincipal, case_id: str, *, for_update: bool = False
) -> CaseRecord:
    case = await uow.get_case(case_id, for_update=for_update)
    if case is None or case.merchant_id != principal.merchant_id:
        raise ProblemError("not_found")
    return case


async def signal(
    deps: Deps, case_id: str, topic: str, payload: dict[str, Any], idempotency_key: str
) -> None:
    try:
        await deps.workflows.send(case_id, topic, payload, idempotency_key)
    except WorkflowUnavailableError as exc:
        log.warning("workflow.send_failed", case_id=case_id, topic=topic)
        raise ProblemError("dependency_unavailable", headers={"Retry-After": "2"}) from exc


def respond(result: CommandResult) -> JSONResponse:
    return JSONResponse(
        public_body(result.body),
        status_code=result.status,
        headers={"Cache-Control": "no-store", **replay_headers(result)},
    )


@router.get("/v1/cases/{case_id}")
async def get_case(case_id: str, request: Request) -> JSONResponse:
    deps, principal = get_deps(request), merchant(request)
    async with deps.store.tenant(request_tenant(request)) as uow:
        case = await owned_case(uow, principal, case_id)
        checks = await uow.list_checks(case_id)
        decision = await uow.latest_decision(case_id)
        message = await decision_copy(uow, case_id, decision.template_id) if decision else None
        payment = await uow.latest_payment(case_id)
        texts: dict[str, str] = {}
        if decision is not None and decision.condition_codes:
            bundle = await BUNDLES.pinned(uow, case)  # LRU: no DB read once warm
            texts = condition_texts(bundle, decision.condition_codes) if bundle else {}
        from onboardkit_api.routes.appeals import appeal_view

        appeal = await appeal_view(uow, case)
    view = project_case(case, checks, decision, message, texts, payment)
    view["appeal"] = appeal
    return JSONResponse(view, headers={"Cache-Control": "no-store"})


@router.post("/v1/cases/{case_id}/messages", status_code=202)
async def post_message(case_id: str, request: Request) -> JSONResponse:
    deps, principal = get_deps(request), merchant(request)
    req, raw = await parse_command(request, PostMessageRequest)

    async def work(uow: TenantUow) -> CommandResult:
        case = await owned_case(uow, principal, case_id, for_update=True)
        if case.status not in MESSAGE_STATUSES:
            raise ProblemError("case_state_conflict")
        message_id = new_id("msg")
        await uow.insert_message(message_id, case_id, "merchant", req.text)
        return CommandResult(202, {"message_id": message_id, "event_cursor": str(case.event_seq)})

    result = await run_command(
        deps,
        request,
        tenant_id=request_tenant(request),
        principal_key=principal.principal_key,
        raw_body=raw,
        work=work,
    )
    message_id = str(result.body["message_id"])
    await signal(
        deps, case_id, TOPIC_MERCHANT_MESSAGE, {"message_id": message_id}, f"msg:{message_id}"
    )
    log.info("message.accepted", case_id=case_id, message_id=message_id)
    return respond(result)


@router.post("/v1/cases/{case_id}/confirm", status_code=202)
async def confirm_profile(case_id: str, request: Request) -> JSONResponse:
    deps, principal = get_deps(request), merchant(request)
    req, raw = await parse_command(request, ConfirmProfileRequest)
    try:
        patch = req.edits.as_profile_patch() if req.edits is not None else {}
    except ValueError as exc:
        raise ProblemError(
            "validation_failed", errors=[FieldError("/edits/channels", "must be unique")]
        ) from exc

    async def work(uow: TenantUow) -> CommandResult:
        case = await owned_case(uow, principal, case_id, for_update=True)
        if case.status != "awaiting_confirmation" or case.profile is None:
            raise ProblemError("case_state_conflict")
        if req.profile_revision != case.profile_revision:
            raise ProblemError("profile_revision_conflict")
        edited = sorted(k for k, v in patch.items() if case.profile.get(k) != v)
        revision = case.profile_revision + 1 if edited else case.profile_revision
        profile = {**case.profile, **{k: patch[k] for k in edited}}
        if not profile.get("country"):
            # Without a country nothing can be decided; ask instead of waitlisting the merchant.
            raise ProblemError(
                "validation_failed", errors=[FieldError("/edits/country", "is required")]
            )
        # status -> verifying blocks further chat/confirm; the workflow pins the bundle and sets
        # profile_confirmed_* when it receives merchant.confirmed.
        await uow.update_case_profile(case_id, profile, revision, "verifying")
        await uow.audit(
            AuditInput(
                "merchant",
                principal.merchant_id,
                "profile.confirm_requested",
                "case",
                case_id,
                case_id=case_id,
                details={"profile_revision": revision, "edited_fields": edited},
            )
        )
        body = {
            "profile_revision": revision,
            "event_cursor": str(case.event_seq),
            "_edited_fields": edited,
        }
        return CommandResult(202, body)

    result = await run_command(
        deps,
        request,
        tenant_id=request_tenant(request),
        principal_key=principal.principal_key,
        raw_body=raw,
        work=work,
    )
    revision = int(result.body["profile_revision"])
    payload = {
        "profile_revision": revision,
        "edited_fields": list(result.body.get("_edited_fields", [])),
    }
    await signal(deps, case_id, TOPIC_MERCHANT_CONFIRMED, payload, f"confirm:{case_id}:{revision}")
    return respond(result)


@router.post("/v1/cases/{case_id}/claim", status_code=202)
async def claim_case(case_id: str, request: Request) -> JSONResponse:
    deps, principal = get_deps(request), merchant(request)
    req, raw = await parse_command(request, ClaimRequest)
    tenant_id = request_tenant(request)
    instant = deps.settings.is_dev

    async def work(uow: TenantUow) -> CommandResult:
        case = await owned_case(uow, principal, case_id, for_update=True)
        if case.claimed:
            return CommandResult(202, {"claim_status": "claimed"})
        try:
            email_token = await deps.vault.tokenize(
                tenant_id, principal.merchant_id, "email", str(req.email)
            )
        except VaultUnavailableError as exc:
            raise ProblemError("dependency_unavailable", headers={"Retry-After": "2"}) from exc
        await uow.set_merchant_claim(principal.merchant_id, email_token, claimed=instant)
        await uow.audit(
            AuditInput(
                "merchant",
                principal.merchant_id,
                "case.claimed" if instant else "case.claim_started",
                "merchant",
                principal.merchant_id,
                case_id=case_id,
            )
        )
        if instant:
            # M1 stub: no email is sent. The link (never the address) goes to the dev log.
            link = f"{deps.settings.web_origin.rstrip('/')}/claim?token={new_id('tok')}"
            log.info("claim.magic_link", case_id=case_id, magic_link=link)
        return CommandResult(202, {"claim_status": "claimed" if instant else "link_sent"})

    result = await run_command(
        deps,
        request,
        tenant_id=tenant_id,
        principal_key=principal.principal_key,
        raw_body=raw,
        work=work,
    )
    return respond(result)
