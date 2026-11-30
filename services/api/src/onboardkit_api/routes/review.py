"""Reviewer API (openapi tag `review`, M2): queue, evidence pack, assignment, analyst decisions,
four-eyes confirmation (P1) and appeal decisions.

Authorization layers: the middleware admits only tenant-scoped `analyst`/`senior_analyst` tokens
(ADR-0010) and binds the RLS tenant from the IdP organization; handlers add object-level rules
(visibility, assignee, senior-only actions, four-eyes, appeal decider != original decider).
Decisions are validated against the case's **pinned** bundle and fail closed when it is missing.
Analyst notes and merchant statements are never logged, evented or traced.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from opentelemetry import metrics, trace
from pydantic import BaseModel, ValidationError

from onboardkit_api.authz import is_senior
from onboardkit_api.commands import CommandResult, publish_events, run_command
from onboardkit_api.deps import Deps, get_deps, request_tenant, staff
from onboardkit_api.evidence import build_pack, pending_proposal
from onboardkit_api.evidence import queue_item_view as item_view
from onboardkit_api.http_utils import (
    COMMAND_BODY_LIMIT,
    parse_command,
    parse_json_object,
    read_body,
    require_json,
    validate_model,
)
from onboardkit_api.problems import FieldError, ProblemError
from onboardkit_api.review_records import (
    AnalystDecisionRecord,
    FullDecision,
    QueueFilter,
    QueueItem,
)
from onboardkit_api.review_service import (
    BUNDLES,
    TEMPLATE_APPROVE,
    TEMPLATE_DECLINE,
    TEMPLATE_OVERTURNED,
    TEMPLATE_UPHELD,
    analyst_decision_row,
    decided_payload,
    effective_policy,
    engine_decision,
    open_item,
    render_copy,
)
from onboardkit_api.routes.cases import respond, signal
from onboardkit_api.schemas import (
    ApproveReviewDecision,
    AssignReviewRequest,
    ConfirmReviewDecisionRequest,
    DeclineReviewDecision,
    OverturnAppealDecision,
    ReviewQueueQuery,
    UnassignReviewRequest,
    UpholdAppealDecision,
)
from onboardkit_api.store import AuditInput, CaseRecord, TenantUow
from onboardkit_core.auth import StaffPrincipal
from onboardkit_core.case_events import CaseEventRecord
from onboardkit_core.constants import TOPIC_APPEAL_DECIDED, TOPIC_REVIEW_DECIDED
from onboardkit_core.ids import new_id
from onboardkit_core.log import get_logger
from onboardkit_policy import (
    Bundle,
    DecisionOutsidePolicyError,
    EffectivePolicy,
    Money,
    PolicyError,
    ReviewOptions,
    check_approval,
    reason_violations,
    review_options,
)

router = APIRouter()
log = get_logger(__name__)
_tracer = trace.get_tracer("onboardkit_api.review")
_decisions = metrics.get_meter("onboardkit_api").create_counter(
    "onboardkit.review.decisions", unit="{decision}"
)
NO_STORE = {"Cache-Control": "no-store"}


def _now() -> datetime:
    return datetime.now(UTC)


def _ctx(request: Request) -> tuple[Deps, StaffPrincipal, str]:
    return get_deps(request), staff(request), request_tenant(request)


def _audit(
    p: StaffPrincipal, action: str, otype: str, oid: str, case_id: str, **details: Any
) -> AuditInput:
    return AuditInput("staff", p.subject, action, otype, oid, case_id=case_id, details=details)


# ---------------------------------------------------------------- queue
def _encode_cursor(sort: str, key: datetime, item_id: str) -> str:
    raw = json.dumps({"s": sort, "k": key.isoformat(), "i": item_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str, sort: str) -> tuple[datetime, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        data = json.loads(raw)
        if data["s"] != sort:
            raise ValueError("sort changed")
        key = datetime.fromisoformat(data["k"])
        if key.tzinfo is None or not isinstance(data["i"], str):
            raise ValueError("bad cursor")
        return key, data["i"]
    except (ValueError, KeyError, TypeError, binascii.Error) as exc:
        raise ProblemError("malformed_request", detail="Invalid cursor") from exc


def _queue_query(request: Request) -> ReviewQueueQuery:
    params = dict(request.query_params)
    try:
        return ReviewQueueQuery.model_validate(params)
    except ValidationError as exc:
        errors = [
            FieldError(f"/{'/'.join(str(p) for p in e['loc'])}", str(e["msg"]))
            for e in exc.errors(include_url=False, include_input=False, include_context=False)
        ]
        raise ProblemError("malformed_request", errors=errors) from exc


@router.get("/v1/review/cases")
async def list_review_queue(request: Request) -> JSONResponse:
    deps, me, tenant = _ctx(request)
    q = _queue_query(request)
    now = _now()
    assignee: str | None
    if q.assignee == "any":
        assignee = None
    elif q.assignee == "unassigned":
        assignee = ""
    elif q.assignee == "me":
        assignee = me.subject
    else:
        if q.assignee != me.subject and not is_senior(me):
            raise ProblemError("forbidden")
        assignee = q.assignee
    f = QueueFilter(
        sort=q.sort,
        limit=q.limit + 1,
        after=_decode_cursor(q.cursor, q.sort) if q.cursor else None,
        kind=q.kind,
        industry_id=q.industry,
        region_id=q.region,
        country=q.country,
        segment=q.segment,
        assignee=assignee,
        due_before=now
        if q.sla_state == "breached"
        else (now + timedelta(hours=4) if q.sla_state == "due_soon" else None),
        due_from=now
        if q.sla_state == "due_soon"
        else (now + timedelta(hours=4) if q.sla_state == "ok" else None),
        opened_before=now - timedelta(hours=q.min_age_hours)
        if q.min_age_hours is not None
        else None,
        opened_from=now - timedelta(hours=q.max_age_hours) if q.max_age_hours is not None else None,
    )
    with _tracer.start_as_current_span("review.list_queue"):
        async with deps.store.tenant(tenant) as uow:
            rows = list(await uow.list_queue(f))
    more = len(rows) > q.limit
    rows = rows[: q.limit]
    next_cursor = None
    if more and rows:
        last = rows[-1]
        next_cursor = _encode_cursor(
            q.sort, last.due_at if q.sort == "due_at" else last.opened_at, last.id
        )
    body = {"items": [item_view(i, now, me.subject) for i in rows], "next_cursor": next_cursor}
    return JSONResponse(body, headers=NO_STORE)


# ---------------------------------------------------------------- evidence pack
async def _visible_items(
    uow: TenantUow, me: StaffPrincipal, case_id: str, *, for_update: bool = False
) -> tuple[Sequence[QueueItem], Sequence[AnalystDecisionRecord]]:
    """ADR-0010: analysts see cases with an open item and closed items they decided; seniors see
    any case with a work item. Anything else is 404 (no existence oracle)."""
    items = await uow.queue_items_for_case(case_id, for_update=for_update)
    if not items:
        raise ProblemError("not_found")
    analyst = await uow.analyst_decisions([i.id for i in items])
    if is_senior(me) or open_item(items) is not None:
        return items, analyst
    if any(a.analyst_sub == me.subject for a in analyst):
        return items, analyst
    raise ProblemError("not_found")


@router.get("/v1/review/cases/{case_id}")
async def get_review_case(case_id: str, request: Request) -> JSONResponse:
    deps, me, tenant = _ctx(request)
    now = _now()
    with _tracer.start_as_current_span("review.get_case", attributes={"case.id": case_id}):
        async with deps.store.tenant(tenant) as uow:
            items, analyst = await _visible_items(uow, me, case_id)
            case = await uow.get_case(case_id)
            if case is None:  # pragma: no cover - FK guarantees it
                raise ProblemError("not_found")
            item = open_item(items) or items[-1]
            decisions = await uow.decisions_for_case(case_id)
            bundle = await BUNDLES.pinned(uow, case)
            eff = effective_policy(bundle, case, decisions) if bundle is not None else None
            appeal = await uow.appeal_for_case(case_id)
            statements = await uow.appeal_statements(appeal.id) if appeal is not None else []
            pack = build_pack(
                case=case,
                item=item,
                items=items,
                now=now,
                me=me.subject,
                bundle=bundle,
                eff=eff,
                checks=await uow.check_details(case_id),
                signals=await uow.case_signals(case_id),
                decisions=decisions,
                analyst=analyst,
                appeal=appeal,
                statements=statements,
                audit=await uow.audit_for_case(case_id, 100),
                summary=await uow.latest_summary(item.id),
            )
            await uow.audit(_audit(me, "review.viewed", "review_item", item.id, case_id))
    return JSONResponse(pack, headers=NO_STORE)


# ---------------------------------------------------------------- assignment
def _assignment(item_id: str, assignee: str | None, at: datetime | None, me: str) -> dict[str, Any]:
    return {
        "review_item_id": item_id,
        "assignee": assignee,
        "assigned_at": at.isoformat().replace("+00:00", "Z") if at else None,
        "assigned_to_me": assignee is not None and assignee == me,
    }


def _check_expected(req: AssignReviewRequest | UnassignReviewRequest, current: str | None) -> None:
    if "expected_assignee" in req.model_fields_set and req.expected_assignee != current:
        raise ProblemError("review_assignment_conflict")


async def _open_for(
    uow: TenantUow, me: StaffPrincipal, case_id: str, item_id: str
) -> tuple[QueueItem, Sequence[QueueItem], Sequence[AnalystDecisionRecord]]:
    items, analyst = await _visible_items(uow, me, case_id, for_update=True)
    item = open_item(items)
    if item is None or item.id != item_id:
        raise ProblemError("review_item_not_open")
    return item, items, analyst


async def _assignment_event(
    uow: TenantUow, case_id: str, item: QueueItem, action: str, new: str | None, me: StaffPrincipal
) -> CaseEventRecord:
    await uow.insert_assignment(
        new_id("asg"), item.id, action, new or item.assignee_sub or me.subject, me.subject
    )
    await uow.audit(
        _audit(me, f"review.{action}", "review_item", item.id, case_id, assignee_sub=new)
    )
    return await uow.append_event(
        case_id,
        "review.assigned",
        {
            "case_id": case_id,
            "review_item_id": item.id,
            "action": action,
            "assignee_sub": new,
            "previous_assignee_sub": item.assignee_sub,
            "actor_sub": me.subject,
        },
    )


async def _finish(deps: Deps, result: CommandResult) -> JSONResponse:
    await publish_events(deps, result.events)
    sig = result.body.get("_signal")
    if isinstance(sig, dict):
        await signal(deps, sig["case_id"], sig["topic"], sig["payload"], sig["key"])
    return respond(result)


@router.post("/v1/review/cases/{case_id}/assign")
async def assign_review_case(case_id: str, request: Request) -> JSONResponse:
    deps, me, tenant = _ctx(request)
    req, raw = await parse_command(request, AssignReviewRequest)
    target = me.subject if req.assignee == "me" else req.assignee

    async def work(uow: TenantUow) -> CommandResult:
        item, _, _ = await _open_for(uow, me, case_id, req.review_item_id)
        _check_expected(req, item.assignee_sub)
        taking_over = item.assignee_sub not in (None, me.subject)
        # Others' items, takeovers and appeal items (decided by seniors) need senior_analyst.
        if (target != me.subject or taking_over or item.kind == "appeal") and not is_senior(me):
            raise ProblemError("forbidden")
        if item.assignee_sub == target:
            return CommandResult(200, _assignment(item.id, target, item.assigned_at, me.subject))
        now = _now()
        await uow.set_assignee(item.id, target, now)
        event = await _assignment_event(uow, case_id, item, "assigned", target, me)
        return CommandResult(200, _assignment(item.id, target, now, me.subject), events=[event])

    result = await run_command(
        deps, request, tenant_id=tenant, principal_key=me.principal_key, raw_body=raw, work=work
    )
    return await _finish(deps, result)


@router.post("/v1/review/cases/{case_id}/unassign")
async def unassign_review_case(case_id: str, request: Request) -> JSONResponse:
    deps, me, tenant = _ctx(request)
    req, raw = await parse_command(request, UnassignReviewRequest)

    async def work(uow: TenantUow) -> CommandResult:
        item, _, _ = await _open_for(uow, me, case_id, req.review_item_id)
        _check_expected(req, item.assignee_sub)
        if item.assignee_sub is None:
            return CommandResult(200, _assignment(item.id, None, None, me.subject))
        if item.assignee_sub != me.subject and not is_senior(me):
            raise ProblemError("forbidden")
        await uow.set_assignee(item.id, None, _now())
        event = await _assignment_event(uow, case_id, item, "unassigned", None, me)
        return CommandResult(200, _assignment(item.id, None, None, me.subject), events=[event])

    result = await run_command(
        deps, request, tenant_id=tenant, principal_key=me.principal_key, raw_body=raw, work=work
    )
    return await _finish(deps, result)


# ---------------------------------------------------------------- decisions
async def _parse_union(
    request: Request, key: str, models: dict[str, type[BaseModel]]
) -> tuple[BaseModel, bytes]:
    body = await read_body(request, COMMAND_BODY_LIMIT)
    require_json(request)
    data = parse_json_object(body)
    tag = data.get(key) if isinstance(data, dict) else None
    model = models.get(tag) if isinstance(tag, str) else None
    if model is None:
        raise ProblemError(
            "validation_failed", errors=[FieldError(f"/{key}", f"must be one of {sorted(models)}")]
        )
    return validate_model(model, data), body


def _outside(err: DecisionOutsidePolicyError) -> ProblemError:
    return ProblemError(
        "decision_outside_policy", errors=[FieldError(v.pointer, v.detail) for v in err.violations]
    )


async def _pinned(
    uow: TenantUow, case: CaseRecord, decisions: Sequence[FullDecision]
) -> tuple[Bundle, EffectivePolicy, ReviewOptions]:
    """The pinned bundle, the case's effective policy and the analyst bounds; nothing is written
    when any is unavailable (409 pinned_bundle_unavailable, ADR-0002)."""
    bundle = await BUNDLES.pinned(uow, case)
    eff = effective_policy(bundle, case, decisions) if bundle is not None else None
    if bundle is None or eff is None:
        raise ProblemError("pinned_bundle_unavailable")
    try:
        return bundle, eff, review_options(bundle, eff)
    except PolicyError as exc:
        raise ProblemError("pinned_bundle_unavailable") from exc


def _role(me: StaffPrincipal) -> Literal["analyst", "senior_analyst"]:
    return "senior_analyst" if is_senior(me) else "analyst"


async def _record_final(
    uow: TenantUow,
    *,
    case: CaseRecord,
    item: QueueItem,
    bundle: Bundle,
    eff: EffectivePolicy,
    decisions: Sequence[FullDecision],
    outcome: Literal["approve", "decline", "uphold", "overturn"],
    reason_code: str,
    note: str | None,
    analyst_sub: str,
    analyst_role: Literal["analyst", "senior_analyst"],
    limit: Money | None,
    condition_codes: Sequence[str],
    summary_agreement: str | None,
    stage: Literal["final", "confirmed"] = "final",
    proposal_id: str | None = None,
) -> tuple[FullDecision, AnalystDecisionRecord, list[CaseEventRecord]]:
    """One transaction: decision + analyst_decisions + queue close + case status + copy + events.
    The caller adds the outcome-specific event and the workflow signal."""
    now = _now()
    approving = outcome in ("approve", "overturn")
    template = {
        "approve": TEMPLATE_APPROVE,
        "decline": TEMPLATE_DECLINE,
        "uphold": TEMPLATE_UPHELD,
        "overturn": TEMPLATE_APPROVE,
    }[outcome]
    choice = {
        "outcome": outcome,
        "reason_code": reason_code,
        "review_item_id": item.id,
        "monthly_limit": limit.model_dump(mode="json") if limit else None,
        "condition_codes": list(condition_codes),
    }
    decision = analyst_decision_row(
        case=case,
        bundle=bundle,
        engine=engine_decision(decisions),
        supersedes=item.opened_decision_id,
        tier="T2_CONDITIONAL" if approving else "DECLINE",
        template_id=template,
        reason_code=reason_code,
        analyst_sub=analyst_sub,
        limit_minor=limit.amount_minor if limit else None,
        currency=limit.currency if limit else None,
        condition_codes=condition_codes,
        choice=choice,
        decision_id=new_id("dec"),
        now=now,
    )
    await uow.insert_decision(case.id, decision)
    summary = await uow.latest_summary(item.id)
    record = AnalystDecisionRecord(
        id=new_id("adc"),
        review_item_id=item.id,
        stage=stage,
        outcome=outcome,
        reason_code=reason_code,
        analyst_sub=analyst_sub,
        analyst_role=analyst_role,
        created_at=now,
        decision_id=decision.id,
        proposal_id=proposal_id,
        note=note,
        summary_id=summary.id if summary else None,
        summary_agreement=summary_agreement if summary else None,
    )
    await uow.insert_analyst_decision(record)
    await uow.close_item(item.id, decision.id, now)
    await uow.set_case_status(case.id, "awaiting_payment" if approving else "declined")
    events: list[CaseEventRecord] = []
    copies = [(template, render_copy(bundle, template, eff, decision.monthly_limit_minor))]
    if outcome == "overturn":
        copies.append((TEMPLATE_OVERTURNED, render_copy(bundle, TEMPLATE_OVERTURNED, eff)))
    for template_id, text in copies:
        message_id = new_id("msg")
        await uow.insert_agent_message(message_id, case.id, template_id, text)
        events.append(
            await uow.append_event(
                case.id, "agent.message", {"message_id": message_id, "template_id": template_id}
            )
        )
    events.append(
        await uow.append_event(case.id, "case.decided", decided_payload(case.id, decision))
    )
    _decisions.add(1, {"outcome": outcome, "stage": stage})
    return decision, record, events


def _result(
    status: str, item_id: str, decision: FullDecision | None, proposal: str | None, case_status: str
) -> dict[str, Any]:
    return {
        "status": status,
        "review_item_id": item_id,
        "decision_id": decision.id if decision else None,
        "proposal_id": proposal,
        "case_status": case_status,
        "tier": decision.tier if decision else None,
        "decided_at": decision.created_at.isoformat().replace("+00:00", "Z") if decision else None,
    }


def _review_decided_event(
    case_id: str,
    item: QueueItem,
    d: FullDecision,
    a: AnalystDecisionRecord,
    analyst_sub: str,
    second: str | None,
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "review_item_id": item.id,
        "analyst_decision_id": a.id,
        "decision_id": d.id,
        "outcome": "approve" if d.tier == "T2_CONDITIONAL" else "decline",
        "tier": d.tier,
        "reason_code": a.reason_code,
        "condition_codes": list(d.condition_codes),
        "monthly_limit": (
            {"amount_minor": d.monthly_limit_minor, "currency": d.currency}
            if d.monthly_limit_minor is not None
            else None
        ),
        "analyst_sub": analyst_sub,
        "second_analyst_sub": second,
        "bundle_hash": d.bundle_hash,
        "bundle_version": d.bundle_version,
        "within_sla": d.created_at <= item.due_at,
    }


def _review_signal(case_id: str, item: QueueItem, d: FullDecision) -> dict[str, Any]:
    outcome = "approve" if d.tier == "T2_CONDITIONAL" else "decline"
    return {
        "case_id": case_id,
        "topic": TOPIC_REVIEW_DECIDED,
        "payload": {"decision_id": d.id, "outcome": outcome, "review_item_id": item.id},
        "key": f"review:{item.id}",
    }


@router.post("/v1/review/cases/{case_id}/decision")
async def decide_review_case(case_id: str, request: Request) -> JSONResponse:
    deps, me, tenant = _ctx(request)
    req, raw = await _parse_union(
        request, "outcome", {"approve": ApproveReviewDecision, "decline": DeclineReviewDecision}
    )
    assert isinstance(req, ApproveReviewDecision | DeclineReviewDecision)  # noqa: S101

    async def work(uow: TenantUow) -> CommandResult:
        item, _, analyst = await _open_for(uow, me, case_id, req.review_item_id)
        if item.kind != "review":
            raise ProblemError("review_item_not_open")
        if item.assignee_sub != me.subject:
            raise ProblemError("review_assignment_conflict")
        case = await uow.get_case(case_id, for_update=True)
        if case is None or case.status != "in_review":
            raise ProblemError("case_state_conflict")
        decisions = await uow.decisions_for_case(case_id)
        bundle, eff, opts = await _pinned(uow, case, decisions)
        limit: Money | None = None
        codes: Sequence[str] = ()
        if isinstance(req, ApproveReviewDecision):
            requested = (
                Money.model_validate(req.monthly_limit.model_dump()) if req.monthly_limit else None
            )
            try:
                terms = check_approval(
                    opts,
                    kind="approve",
                    reason_code=req.reason_code,
                    monthly_limit=requested,
                    additional_condition_codes=req.additional_condition_codes,
                )
            except DecisionOutsidePolicyError as exc:
                raise _outside(exc) from exc
            limit, codes = terms.monthly_limit, [c.code for c in terms.conditions]
        else:
            bad = reason_violations(opts, "decline", req.reason_code)
            if bad:
                raise _outside(DecisionOutsidePolicyError(bad))
            if opts.four_eyes_required_for_decline:  # P1: record a proposal, a senior confirms
                if pending_proposal(item, analyst) is not None:
                    raise ProblemError("four_eyes_conflict")
                proposal = AnalystDecisionRecord(
                    id=new_id("adc"),
                    review_item_id=item.id,
                    stage="proposed",
                    outcome="decline",
                    reason_code=req.reason_code,
                    analyst_sub=me.subject,
                    analyst_role=_role(me),
                    created_at=_now(),
                    note=req.note,
                )
                await uow.insert_analyst_decision(proposal)
                await uow.audit(
                    _audit(
                        me,
                        "review.proposed",
                        "review_item",
                        item.id,
                        case_id,
                        reason_code=req.reason_code,
                    )
                )
                body = _result("awaiting_second_approval", item.id, None, proposal.id, case.status)
                return CommandResult(202, body)
        outcome: Literal["approve", "decline"] = (
            "approve" if isinstance(req, ApproveReviewDecision) else "decline"
        )
        decision, record, events = await _record_final(
            uow,
            case=case,
            item=item,
            bundle=bundle,
            eff=eff,
            decisions=decisions,
            outcome=outcome,
            reason_code=req.reason_code,
            note=req.note,
            analyst_sub=me.subject,
            analyst_role=_role(me),
            limit=limit,
            condition_codes=codes,
            summary_agreement=req.summary_agreement,
        )
        events.append(
            await uow.append_event(
                case_id,
                "review.decided",
                _review_decided_event(case_id, item, decision, record, me.subject, None),
            )
        )
        await uow.audit(
            AuditInput(
                "staff",
                me.subject,
                "review.decided",
                "decision",
                decision.id,
                case_id=case_id,
                bundle_hash=decision.bundle_hash,
                details={
                    "outcome": outcome,
                    "reason_code": req.reason_code,
                    "review_item_id": item.id,
                },
            )
        )
        status = "awaiting_payment" if outcome == "approve" else "declined"
        body = _result("decided", item.id, decision, None, status)
        body["_signal"] = _review_signal(case_id, item, decision)
        return CommandResult(200, body, events=events)

    with _tracer.start_as_current_span("review.decide", attributes={"case.id": case_id}):
        result = await run_command(
            deps, request, tenant_id=tenant, principal_key=me.principal_key, raw_body=raw, work=work
        )
    return await _finish(deps, result)


@router.post("/v1/review/cases/{case_id}/decision/confirm")
async def confirm_review_decision(case_id: str, request: Request) -> JSONResponse:
    deps, me, tenant = _ctx(request)
    req, raw = await parse_command(request, ConfirmReviewDecisionRequest)

    async def work(uow: TenantUow) -> CommandResult:
        items, analyst = await _visible_items(uow, me, case_id, for_update=True)
        item = open_item(items)
        if item is None:
            raise ProblemError("review_item_not_open")
        proposal = pending_proposal(item, analyst)
        if proposal is None or proposal.id != req.proposal_id:
            raise ProblemError("four_eyes_conflict")
        if proposal.analyst_sub == me.subject:
            raise ProblemError("four_eyes_conflict")
        case = await uow.get_case(case_id, for_update=True)
        if case is None or case.status != "in_review":
            raise ProblemError("case_state_conflict")
        if not req.confirm:
            await uow.insert_analyst_decision(
                AnalystDecisionRecord(
                    id=new_id("adc"),
                    review_item_id=item.id,
                    stage="rejected",
                    outcome="decline",
                    reason_code=proposal.reason_code,
                    analyst_sub=me.subject,
                    analyst_role=_role(me),
                    created_at=_now(),
                    proposal_id=proposal.id,
                    note=req.note,
                )
            )
            await uow.audit(_audit(me, "review.proposal_rejected", "review_item", item.id, case_id))
            return CommandResult(
                200, _result("proposal_rejected", item.id, None, proposal.id, case.status)
            )
        decisions = await uow.decisions_for_case(case_id)
        bundle, eff, _ = await _pinned(uow, case, decisions)
        decision, record, events = await _record_final(
            uow,
            case=case,
            item=item,
            bundle=bundle,
            eff=eff,
            decisions=decisions,
            outcome="decline",
            reason_code=proposal.reason_code,
            note=req.note,
            analyst_sub=me.subject,
            analyst_role=_role(me),
            limit=None,
            condition_codes=(),
            summary_agreement=None,
            stage="confirmed",
            proposal_id=proposal.id,
        )
        events.append(
            await uow.append_event(
                case_id,
                "review.decided",
                _review_decided_event(
                    case_id, item, decision, record, proposal.analyst_sub, me.subject
                ),
            )
        )
        await uow.audit(
            _audit(
                me,
                "review.decided",
                "decision",
                decision.id,
                case_id,
                outcome="decline",
                four_eyes=True,
            )
        )
        body = _result("decided", item.id, decision, proposal.id, "declined")
        body["_signal"] = _review_signal(case_id, item, decision)
        return CommandResult(200, body, events=events)

    result = await run_command(
        deps, request, tenant_id=tenant, principal_key=me.principal_key, raw_body=raw, work=work
    )
    return await _finish(deps, result)


# ---------------------------------------------------------------- appeal decisions
@router.post("/v1/review/cases/{case_id}/appeal/decision")
async def decide_appeal(case_id: str, request: Request) -> JSONResponse:
    deps, me, tenant = _ctx(request)
    req, raw = await _parse_union(
        request, "outcome", {"uphold": UpholdAppealDecision, "overturn": OverturnAppealDecision}
    )
    assert isinstance(req, UpholdAppealDecision | OverturnAppealDecision)  # noqa: S101

    async def work(uow: TenantUow) -> CommandResult:
        items, _ = await _visible_items(uow, me, case_id, for_update=True)
        appeal = await uow.appeal_for_case(case_id)
        item = open_item(items)
        if appeal is None or appeal.id != req.appeal_id:
            raise ProblemError("appeal_not_available")
        if item is None or item.appeal_id != appeal.id:
            closed = any(i.appeal_id == appeal.id and i.closed_at is not None for i in items)
            raise ProblemError("appeal_closed" if closed else "review_item_not_open")
        if item.assignee_sub != me.subject:
            raise ProblemError("review_assignment_conflict")
        decisions = await uow.decisions_for_case(case_id)
        appealed = next((d for d in decisions if d.id == appeal.appealed_decision_id), None)
        # Balaji 2026-11-30: never the analyst who made the decision under appeal.
        if appealed is not None and appealed.decided_by == me.subject:
            raise ProblemError("forbidden", detail="The original decider cannot decide the appeal")
        case = await uow.get_case(case_id, for_update=True)
        if case is None or case.status != "declined":
            raise ProblemError("case_state_conflict")
        bundle, eff, opts = await _pinned(uow, case, decisions)
        limit: Money | None = None
        codes: Sequence[str] = ()
        if isinstance(req, OverturnAppealDecision):
            requested = (
                Money.model_validate(req.monthly_limit.model_dump()) if req.monthly_limit else None
            )
            try:
                terms = check_approval(
                    opts,
                    kind="appeal_overturn",
                    reason_code=req.reason_code,
                    monthly_limit=requested,
                    additional_condition_codes=req.additional_condition_codes,
                )
            except DecisionOutsidePolicyError as exc:
                raise _outside(exc) from exc
            limit, codes = terms.monthly_limit, [c.code for c in terms.conditions]
            outcome: Literal["uphold", "overturn"] = "overturn"
        else:
            bad = reason_violations(opts, "appeal_uphold", req.reason_code)
            if bad:
                raise _outside(DecisionOutsidePolicyError(bad))
            outcome = "uphold"
        decision, record, events = await _record_final(
            uow,
            case=case,
            item=item,
            bundle=bundle,
            eff=eff,
            decisions=decisions,
            outcome=outcome,
            reason_code=req.reason_code,
            note=req.note,
            analyst_sub=me.subject,
            analyst_role=_role(me),
            limit=limit,
            condition_codes=codes,
            summary_agreement=req.summary_agreement,
        )
        verdict = "upheld" if outcome == "uphold" else "overturned"
        events.append(
            await uow.append_event(
                case_id,
                "appeal.decided",
                {
                    "case_id": case_id,
                    "appeal_id": appeal.id,
                    "review_item_id": item.id,
                    "analyst_decision_id": record.id,
                    "decision_id": decision.id,
                    "superseded_decision_id": appeal.appealed_decision_id,
                    "outcome": verdict,
                    "reason_code": req.reason_code,
                    "analyst_sub": me.subject,
                    "bundle_hash": decision.bundle_hash,
                    "bundle_version": decision.bundle_version,
                    "within_sla": decision.created_at <= appeal.due_at,
                },
            )
        )
        await uow.audit(
            _audit(
                me,
                "appeal.decided",
                "appeal",
                appeal.id,
                case_id,
                outcome=verdict,
                reason_code=req.reason_code,
            )
        )
        status = "awaiting_payment" if outcome == "overturn" else "declined"
        body: dict[str, Any] = {
            "appeal_id": appeal.id,
            "outcome": verdict,
            "decision_id": decision.id,
            "case_status": status,
            "decided_at": decision.created_at.isoformat().replace("+00:00", "Z"),
            "_signal": {
                "case_id": case_id,
                "topic": TOPIC_APPEAL_DECIDED,
                "payload": {"decision_id": decision.id, "outcome": verdict, "appeal_id": appeal.id},
                "key": f"appeal:{appeal.id}",
            },
        }
        return CommandResult(200, body, events=events)

    with _tracer.start_as_current_span("review.decide_appeal", attributes={"case.id": case_id}):
        result = await run_command(
            deps, request, tenant_id=tenant, principal_key=me.principal_key, raw_body=raw, work=work
        )
    return await _finish(deps, result)
