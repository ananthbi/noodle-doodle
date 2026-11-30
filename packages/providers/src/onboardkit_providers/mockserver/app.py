"""Mock vendor server (:8900). Emulates the slices of the Persona, OpenSanctions, Middesk and PayPal
HTTP APIs that the adapters call, plus browser pages for the hosted flows, and fires signed webhooks
at the api (`API_WEBHOOK_URL`, e.g. `http://api:8000/v1/webhooks`; the vendor name is appended).

* Persona webhooks: `Persona-Signature` with `MOCK_WEBHOOK_SECRET` (same scheme as real Persona).
* PayPal webhooks: Standard Webhooks headers with `MOCK_WEBHOOK_SECRET` (the mock cannot hold
  PayPal's signing certificate; `PayPalPayments(webhook_scheme="standard")` verifies these).

State is in memory (one process). Synthetic data only. Never run with ENV=prod.
"""

from __future__ import annotations

import asyncio
import html
import json
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
import structlog
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic_settings import BaseSettings, SettingsConfigDict

from onboardkit_providers.mock_logic import (
    KYC_OUTCOMES,
    KycOutcome,
    kyb_naics,
    kyb_status,
    sanctions_hits,
    tin_verification_status,
)
from onboardkit_providers.settings import ProviderSettings
from onboardkit_providers.signing import persona_sign, standard_webhooks_headers

log = structlog.get_logger("onboardkit_providers.mockserver")

_PERSONA_EVENT = {
    "approved": "inquiry.approved",
    "declined": "inquiry.declined",
    "needs_review": "inquiry.marked-for-review",
}


class MockServerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    env: Literal["local", "test", "sandbox", "prod"] = "local"
    mock_vendor_public_url: str = "http://localhost:8900"
    api_webhook_url: str = "http://localhost:8000/v1/webhooks"
    webhook_attempts: int = 3


@dataclass
class Delivery:
    vendor: str
    event_type: str
    status_code: int | None = None
    attempts: int = 0


@dataclass
class MockState:
    inquiries: dict[str, dict[str, Any]] = field(default_factory=dict)
    businesses: dict[str, dict[str, Any]] = field(default_factory=dict)
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    idempotency: dict[tuple[str, str], str] = field(default_factory=dict)
    deliveries: list[Delivery] = field(default_factory=list)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _require_auth(authorization: str | None) -> None:
    if not authorization:
        raise HTTPException(status_code=401, detail="missing credentials")


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)}</title></head><body><main><h1>{html.escape(title)}</h1>{body}</main></body></html>"
    )


def create_app(
    settings: MockServerSettings | None = None,
    *,
    webhook_secret: str | None = None,
    webhook_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    cfg = settings or MockServerSettings()
    if cfg.env == "prod":
        raise RuntimeError("the mock vendor server must not run with ENV=prod")
    secret = webhook_secret or ProviderSettings(env=cfg.env).mock_secret()
    public = cfg.mock_vendor_public_url.rstrip("/")
    state = MockState()
    app = FastAPI(title="OnboardKit mock vendors", docs_url=None, redoc_url=None)
    app.state.mock = state

    async def deliver(vendor: str, event_type: str, headers: dict[str, str], body: bytes) -> None:
        record = Delivery(vendor=vendor, event_type=event_type)
        state.deliveries.append(record)
        url = f"{cfg.api_webhook_url.rstrip('/')}/{vendor}"
        async with httpx.AsyncClient(
            transport=webhook_transport, timeout=5.0, trust_env=False
        ) as c:
            for attempt in range(1, cfg.webhook_attempts + 1):
                record.attempts = attempt
                try:
                    resp = await c.post(
                        url, content=body, headers={**headers, "Content-Type": "application/json"}
                    )
                    record.status_code = resp.status_code
                    if resp.status_code < 500:
                        break
                except httpx.HTTPError:
                    record.status_code = None
                if attempt < cfg.webhook_attempts:
                    await asyncio.sleep(0.2 * 2 ** (attempt - 1))
        log.info("mock.webhook", vendor=vendor, event_type=event_type, status=record.status_code)

    def idempotent(scope: str, key: str | None, make: Any) -> str:
        if key and (scope, key) in state.idempotency:
            return state.idempotency[(scope, key)]
        obj_id: str = make()
        if key:
            state.idempotency[(scope, key)] = obj_id
        return obj_id

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    # ------------------------------------------------------------ Persona
    def inquiry_body(inq_id: str) -> dict[str, Any]:
        inq = state.inquiries[inq_id]
        body: dict[str, Any] = {
            "data": {
                "type": "inquiry",
                "id": inq_id,
                "attributes": {"status": inq["status"], "reference-id": inq["reference_id"]},
            }
        }
        outcome = inq.get("outcome")
        if outcome is not None and inq.get("kyb"):
            # Hosted KYB (Persona business inquiry): registry lookup + Business Number. UBOs are
            # collected in the hosted flow and follow the inquiry status.
            ver = {"approved": "passed", "declined": "failed"}.get(outcome, "requires_retry")
            body["included"] = [
                {
                    "type": "verification/business-registrations-lookup",
                    "id": f"ver_{inq_id[4:]}r",
                    "attributes": {"status": ver},
                },
                {
                    "type": "verification/business-tin",
                    "id": f"ver_{inq_id[4:]}b",
                    "attributes": {"status": ver},
                },
            ]
        elif outcome is not None:
            gov = "passed" if outcome == "approved" else "failed"
            body["included"] = [
                {
                    "type": "verification/government-id",
                    "id": f"ver_{inq_id[4:]}g",
                    "attributes": {"status": gov},
                },
                {
                    "type": "verification/database-tin",
                    "id": f"ver_{inq_id[4:]}t",
                    "attributes": {"status": tin_verification_status(outcome)},
                },
            ]
        return body

    @app.post("/persona/api/v1/inquiries", status_code=201)
    async def persona_create(
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_auth(authorization)
        payload = await request.json()
        attrs = payload.get("data", {}).get("attributes", {})
        ref = str(attrs.get("reference-id", ""))
        kyb = str(attrs.get("inquiry-template-id", "")).endswith("_kyb")

        def make() -> str:
            inq_id = "inq_" + secrets.token_hex(10)
            state.inquiries[inq_id] = {
                "reference_id": ref,
                "status": "created",
                "outcome": None,
                "kyb": kyb,
            }
            return inq_id

        return inquiry_body(idempotent("persona", idempotency_key, make))

    @app.get("/persona/api/v1/inquiries/{inquiry_id}")
    async def persona_get(inquiry_id: str, authorization: str | None = Header(default=None)) -> Any:
        _require_auth(authorization)
        if inquiry_id not in state.inquiries:
            return JSONResponse({"errors": [{"title": "Not found"}]}, status_code=404)
        return inquiry_body(inquiry_id)

    @app.get("/persona/verify")
    async def persona_hosted(inquiry_id: str = Query(alias="inquiry-id")) -> HTMLResponse:
        if inquiry_id not in state.inquiries:
            raise HTTPException(status_code=404)
        safe = html.escape(inquiry_id)
        links = "".join(
            f"<li><a href='/persona/verify/{safe}/complete?outcome={o}'>Finish as {o}</a></li>"
            for o in KYC_OUTCOMES
        )
        return _page(
            "Mock identity verification", f"<p>Sandbox inquiry {safe}.</p><ul>{links}</ul>"
        )

    @app.get("/persona/verify/{inquiry_id}/complete")
    async def persona_complete(
        inquiry_id: str, background: BackgroundTasks, outcome: KycOutcome = "approved"
    ) -> HTMLResponse:
        inq = state.inquiries.get(inquiry_id)
        if inq is None:
            raise HTTPException(status_code=404)
        inq["status"], inq["outcome"] = outcome, outcome
        event = {
            "data": {
                "type": "event",
                "id": "evt_" + secrets.token_hex(10),
                "attributes": {
                    "name": _PERSONA_EVENT[outcome],
                    "created-at": _now(),
                    "payload": {"data": inquiry_body(inquiry_id)["data"]},
                },
            }
        }
        body = json.dumps(event, separators=(",", ":")).encode()
        headers = {"Persona-Signature": persona_sign(secret, int(time.time()), body)}
        background.add_task(deliver, "persona", _PERSONA_EVENT[outcome], headers, body)
        return _page("Verification submitted", "<p>You can return to OnboardKit.</p>")

    # ------------------------------------------------------------ OpenSanctions
    @app.post("/opensanctions/match/{dataset}")
    async def opensanctions_match(
        dataset: str, request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        _require_auth(authorization)
        payload = await request.json()
        responses: dict[str, Any] = {}
        for qid, query in payload.get("queries", {}).items():
            names = query.get("properties", {}).get("name", [])
            hits = sanctions_hits(" ".join(str(n) for n in names))
            responses[qid] = {
                "status": 200,
                "results": [
                    {
                        "id": f"mock-entity-{i}",
                        "caption": "Synthetic Listed Entity",
                        "schema": query.get("schema", "Thing"),
                        "score": h.score,
                        "match": h.match,
                        "datasets": ["mock_sanctions"],
                        "features": h.features(),
                        "properties": {},
                    }
                    for i, h in enumerate(hits)
                ],
                "total": {"value": len(hits), "relation": "eq"},
            }
        return {"responses": responses, "limit": 5}

    # ------------------------------------------------------------ Middesk
    @app.post("/middesk/v1/businesses", status_code=201)
    async def middesk_create(
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_auth(authorization)
        payload = await request.json()

        def make() -> str:
            biz_id = "biz_" + secrets.token_hex(10)
            name = str(payload.get("name", ""))
            state.businesses[biz_id] = {"status": kyb_status(name), "naics": kyb_naics(name)}
            return biz_id

        biz_id = idempotent("middesk", idempotency_key, make)
        return {"object": "business", "id": biz_id, "status": "pending"}

    @app.get("/middesk/v1/businesses/{business_id}")
    async def middesk_get(
        business_id: str, authorization: str | None = Header(default=None)
    ) -> Any:
        _require_auth(authorization)
        biz = state.businesses.get(business_id)
        if biz is None:
            return JSONResponse({"errors": [{"message": "not found"}]}, status_code=404)
        body: dict[str, Any] = {"object": "business", "id": business_id, "status": biz["status"]}
        if biz.get("naics"):
            body["industry_classification"] = {
                "status": "completed",
                "categories": [{"classification_system": "NAICS", "code": biz["naics"]}],
            }
        return body

    # ------------------------------------------------------------ PayPal
    @app.post("/paypal/v1/oauth2/token")
    async def paypal_token(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        if not authorization or not authorization.startswith("Basic "):
            raise HTTPException(status_code=401)
        return {
            "access_token": "A21mock" + secrets.token_hex(8),
            "token_type": "Bearer",
            "expires_in": 32400,
        }

    def order_body(order_id: str) -> dict[str, Any]:
        order = state.orders[order_id]
        return {
            "id": order_id,
            "status": order["status"],
            "links": [
                {
                    "href": f"{public}/paypal/v2/checkout/orders/{order_id}",
                    "rel": "self",
                    "method": "GET",
                },
                {
                    "href": f"{public}/paypal/checkoutnow?token={order_id}",
                    "rel": "approve",
                    "method": "GET",
                },
            ],
        }

    @app.post("/paypal/v2/checkout/orders", status_code=201)
    async def paypal_create_order(
        request: Request,
        authorization: str | None = Header(default=None),
        paypal_request_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401)
        payload = await request.json()
        unit = payload["purchase_units"][0]

        def make() -> str:
            order_id = secrets.token_hex(8).upper()
            state.orders[order_id] = {
                "status": "CREATED",
                "custom_id": unit.get("custom_id"),
                "amount": unit["amount"],
            }
            return order_id

        return order_body(idempotent("paypal", paypal_request_id, make))

    @app.get("/paypal/v2/checkout/orders/{order_id}")
    async def paypal_get_order(order_id: str) -> Any:
        if order_id not in state.orders:
            return JSONResponse({"name": "RESOURCE_NOT_FOUND"}, status_code=404)
        return order_body(order_id)

    @app.get("/paypal/checkoutnow")
    async def paypal_checkout(token: str) -> HTMLResponse:
        order = state.orders.get(token)
        if order is None:
            raise HTTPException(status_code=404)
        safe = html.escape(token)
        amount = html.escape(f"{order['amount']['value']} {order['amount']['currency_code']}")
        return _page(
            "Mock PayPal sandbox checkout",
            f"<p>Sandbox buyer test payment of {amount}.</p>"
            f"<p><a id='approve' href='/paypal/checkoutnow/{safe}/approve'>Approve payment</a></p>",
        )

    @app.get("/paypal/checkoutnow/{order_id}/approve")
    async def paypal_approve(order_id: str, background: BackgroundTasks) -> HTMLResponse:
        order = state.orders.get(order_id)
        if order is None:
            raise HTTPException(status_code=404)
        if order["status"] != "COMPLETED":
            order["status"] = "COMPLETED"
            event_id = "WH-" + secrets.token_hex(12).upper()
            event: dict[str, Any] = {
                "id": event_id,
                "event_version": "1.0",
                "create_time": _now(),
                "resource_type": "capture",
                "event_type": "PAYMENT.CAPTURE.COMPLETED",
                "summary": "Payment completed",
                "resource": {
                    "id": "CAP" + secrets.token_hex(8).upper(),
                    "status": "COMPLETED",
                    "amount": order["amount"],
                    "custom_id": order["custom_id"],
                    "supplementary_data": {"related_ids": {"order_id": order_id}},
                },
            }
            body = json.dumps(event, separators=(",", ":")).encode()
            headers = standard_webhooks_headers(secret, event_id, body)
            background.add_task(deliver, "paypal", "PAYMENT.CAPTURE.COMPLETED", headers, body)
        return _page("Payment approved", "<p>You can return to OnboardKit.</p>")

    # ------------------------------------------------------------ test helpers
    @app.get("/_mock/deliveries")
    async def deliveries() -> list[dict[str, Any]]:
        return [vars(d) for d in state.deliveries]

    return app
