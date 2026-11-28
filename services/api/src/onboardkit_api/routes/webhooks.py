"""POST /v1/webhooks/{vendor}: verify -> parse -> resolve -> dedupe -> signal (openapi.yaml).

Nothing in the body is read before the signature and timestamp verify over the raw bytes. The body
is
never logged; only its SHA-256 and the PII-free facts the workflow needs are kept.
"""

from __future__ import annotations

import hashlib

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from opentelemetry import metrics, trace

from onboardkit_api.deps import get_deps
from onboardkit_api.http_utils import WEBHOOK_BODY_LIMIT, read_body, require_json
from onboardkit_api.problems import ProblemError
from onboardkit_api.store import AuditInput
from onboardkit_api.webhooks import WebhookParseError
from onboardkit_api.workflows import WorkflowUnavailableError
from onboardkit_core.log import get_logger
from onboardkit_providers.errors import (
    CircuitOpenError,
    VendorTimeoutError,
    VendorUnavailableError,
)

router = APIRouter()
log = get_logger(__name__)
_tracer = trace.get_tracer("onboardkit_api.webhooks")
_received = metrics.get_meter("onboardkit_api").create_counter("onboardkit.webhooks.received")


@router.post("/v1/webhooks/{vendor}")
async def receive_vendor_webhook(vendor: str, request: Request) -> JSONResponse:
    deps = get_deps(request)
    source = deps.webhook_sources.get(vendor)
    if source is None:
        raise ProblemError("webhook_vendor_unknown")
    body = await read_body(request, WEBHOOK_BODY_LIMIT)
    require_json(request)

    with _tracer.start_as_current_span("webhook.verify", attributes={"vendor": vendor}):
        try:
            verified = await source.verify(dict(request.headers), body)
        except (VendorUnavailableError, VendorTimeoutError, CircuitOpenError) as exc:
            raise ProblemError("dependency_unavailable", headers={"Retry-After": "30"}) from exc
        except Exception:
            verified = False
    if not verified:
        _received.add(1, {"vendor": vendor, "outcome": "signature_invalid"})
        log.warning("webhook.rejected", vendor=vendor, reason="signature_invalid")
        raise ProblemError("webhook_signature_invalid")

    try:
        facts = source.extract(body)
    except WebhookParseError as exc:
        raise ProblemError("malformed_request", detail="Webhook body is not understood") from exc
    if not (0 < len(facts.vendor_event_id) <= 128 and 0 < len(facts.event_type) <= 128):
        raise ProblemError("malformed_request", detail="Webhook body is not understood")

    resolved: tuple[str, str] | None = None
    async with deps.store.unscoped() as lookup:
        for provider in source.ref_providers:
            resolved = await lookup.resolve_vendor_ref(provider, facts.vendor_ref)
            if resolved is not None:
                break
    if resolved is None:
        log.warning("webhook.unresolved", vendor=vendor, vendor_event_id=facts.vendor_event_id)
        raise ProblemError("not_found")
    tenant_id, case_id = resolved

    body_sha256 = hashlib.sha256(body).hexdigest()
    async with deps.store.tenant(tenant_id) as uow:
        inserted = await uow.insert_webhook_receipt(
            vendor, facts.vendor_event_id, case_id, facts.event_type, body_sha256
        )
        needs_signal = facts.topic is not None
        if inserted:
            await uow.audit(
                AuditInput(
                    "service",
                    f"webhook:{vendor}",
                    "webhook.received",
                    "webhook",
                    facts.vendor_event_id,
                    case_id=case_id,
                    details={"vendor": vendor, "event_type": facts.event_type},
                )
            )
        else:
            receipt = await uow.get_webhook_receipt(vendor, facts.vendor_event_id)
            # A verified duplicate whose earlier signal failed is re-signalled (DBOS dedupes).
            needs_signal = needs_signal and receipt is not None and not receipt.signalled

    if needs_signal and facts.topic is not None:
        try:
            await deps.workflows.send(
                case_id, facts.topic, facts.signal_payload, f"{vendor}:{facts.vendor_event_id}"
            )
        except WorkflowUnavailableError as exc:
            raise ProblemError("dependency_unavailable", headers={"Retry-After": "30"}) from exc
        async with deps.store.tenant(tenant_id) as uow:
            await uow.mark_webhook_signalled(vendor, facts.vendor_event_id)

    outcome = "accepted" if inserted else "duplicate"
    _received.add(1, {"vendor": vendor, "outcome": outcome})
    log.info(
        "webhook.processed",
        vendor=vendor,
        case_id=case_id,
        tenant_id=tenant_id,
        vendor_event_id=facts.vendor_event_id,
        event_type=facts.event_type,
        outcome=outcome,
    )
    return JSONResponse({"status": outcome})
