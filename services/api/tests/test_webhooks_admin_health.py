"""Webhook ingress (verify -> parse -> resolve -> dedupe -> signal), admin tenants, probes."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from onboardkit_api.app import create_app
from onboardkit_api.deps import Deps
from onboardkit_api.testing import FakeBus, FakeWorkflows, MemoryStore, bearer, idem, make_test_deps
from onboardkit_api.webhooks import PaymentsWebhookSource
from onboardkit_core.constants import TOPIC_PAYMENT_COMPLETED
from onboardkit_providers.mocks import MockPayments
from onboardkit_providers.settings import DEV_MOCK_WEBHOOK_SECRET
from onboardkit_providers.signing import standard_webhooks_headers

NewSession = Callable[[], Awaitable[dict[str, Any]]]
SIGNED = {"x-test-signature": "valid", "content-type": "application/json"}


def wh_body(event_id: str = "WH-1", ref: str = "ORDER1", completed: bool = True) -> bytes:
    return json.dumps(
        {"id": event_id, "type": "PAYMENT.CAPTURE.COMPLETED", "ref": ref, "completed": completed}
    ).encode()


@pytest.fixture
async def paid_case(deps: Deps, new_session: NewSession) -> dict[str, Any]:
    s = await new_session()
    store = deps.store
    assert isinstance(store, MemoryStore)
    store.seed_payment("ten_default", s["case_id"], "ORDER1")
    return s


async def test_webhook_rejects_bad_signature_before_parsing(
    client: httpx.AsyncClient, deps: Deps, paid_case: dict[str, Any]
) -> None:
    resp = await client.post(
        "/v1/webhooks/paypal",
        content=b"{not even json",
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 401
    assert resp.json()["code"] == "webhook_signature_invalid"
    workflows = deps.workflows
    assert isinstance(workflows, FakeWorkflows)
    assert workflows.sent == []


async def test_webhook_accepts_then_dedupes(
    client: httpx.AsyncClient, deps: Deps, paid_case: dict[str, Any]
) -> None:
    first = await client.post("/v1/webhooks/paypal", content=wh_body(), headers=SIGNED)
    assert first.status_code == 200
    assert first.json() == {"status": "accepted"}
    dup = await client.post("/v1/webhooks/paypal", content=wh_body(), headers=SIGNED)
    assert dup.json() == {"status": "duplicate"}
    workflows = deps.workflows
    assert isinstance(workflows, FakeWorkflows)
    assert len(workflows.sent) == 1
    case_id, topic, payload, key = workflows.sent[0]
    assert (case_id, topic, key) == (paid_case["case_id"], TOPIC_PAYMENT_COMPLETED, "paypal:WH-1")
    assert payload == {"order_id": "ORDER1", "vendor_event_id": "WH-1"}
    store = deps.store
    assert isinstance(store, MemoryStore)
    tenant, receipt = store.state.receipts[("paypal", "WH-1")]
    assert tenant == "ten_default"
    assert receipt.signalled
    actions = [row[0].action for row in store.state.audit["ten_default"]]
    assert actions.count("webhook.received") == 1


async def test_webhook_failed_signal_is_retried_on_duplicate(
    client: httpx.AsyncClient, deps: Deps, paid_case: dict[str, Any]
) -> None:
    workflows = deps.workflows
    assert isinstance(workflows, FakeWorkflows)
    workflows.fail = True
    first = await client.post("/v1/webhooks/paypal", content=wh_body(), headers=SIGNED)
    assert first.status_code == 503
    workflows.fail = False
    retry = await client.post("/v1/webhooks/paypal", content=wh_body(), headers=SIGNED)
    assert retry.json() == {"status": "duplicate"}
    assert len(workflows.sent) == 1
    again = await client.post("/v1/webhooks/paypal", content=wh_body(), headers=SIGNED)
    assert again.json() == {"status": "duplicate"}
    assert len(workflows.sent) == 1  # already signalled: no second send


async def test_webhook_unknown_ref_vendor_and_noop_events(
    client: httpx.AsyncClient, deps: Deps, paid_case: dict[str, Any]
) -> None:
    unknown_ref = await client.post(
        "/v1/webhooks/paypal", content=wh_body("WH-2", ref="NOPE"), headers=SIGNED
    )
    assert unknown_ref.status_code == 404
    unknown_vendor = await client.post("/v1/webhooks/stripe", content=wh_body(), headers=SIGNED)
    assert unknown_vendor.json()["code"] == "webhook_vendor_unknown"
    noop = await client.post(
        "/v1/webhooks/paypal", content=wh_body("WH-3", completed=False), headers=SIGNED
    )
    assert noop.json() == {"status": "accepted"}
    workflows = deps.workflows
    assert isinstance(workflows, FakeWorkflows)
    assert workflows.sent == []
    garbled = await client.post("/v1/webhooks/paypal", content=b'{"x": 1}', headers=SIGNED)
    assert garbled.status_code == 400
    too_big = await client.post(
        "/v1/webhooks/paypal", content=b"{" + b" " * 300_000 + b"}", headers=SIGNED
    )
    assert too_big.status_code == 413


async def test_webhook_with_real_mock_provider_signature(new_session: NewSession) -> None:
    """End to end with onboardkit_providers' MockPayments (Standard Webhooks signing)."""
    provider = MockPayments(DEV_MOCK_WEBHOOK_SECRET)
    deps = make_test_deps(webhook_sources={"paypal": PaymentsWebhookSource(provider, "paypal")})
    app: FastAPI = create_app(deps)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api.test"
    ) as c:
        s = (await c.post("/v1/sessions", headers=idem())).json()
        store = deps.store
        assert isinstance(store, MemoryStore)
        store.seed_payment("ten_default", s["case_id"], "ORDXYZ")
        body = json.dumps(
            {
                "id": "WH-REAL-1",
                "event_type": "PAYMENT.CAPTURE.COMPLETED",
                "resource": {
                    "amount": {"currency_code": "USD", "value": "1.00"},
                    "supplementary_data": {"related_ids": {"order_id": "ORDXYZ"}},
                },
            }
        ).encode()
        headers = standard_webhooks_headers(DEV_MOCK_WEBHOOK_SECRET, "msg_1", body)
        ok = await c.post(
            "/v1/webhooks/paypal",
            content=body,
            headers={**headers, "content-type": "application/json"},
        )
        stale_headers = standard_webhooks_headers(
            DEV_MOCK_WEBHOOK_SECRET, "msg_2", body, now=time.time() - 3600
        )
        stale = await c.post(
            "/v1/webhooks/paypal",
            content=body,
            headers={**stale_headers, "content-type": "application/json"},
        )
    assert ok.status_code == 200, ok.text
    workflows = deps.workflows
    assert isinstance(workflows, FakeWorkflows)
    assert workflows.sent[0][2]["amount_minor"] == 100
    assert stale.status_code == 401  # outside the 5-minute replay window


async def test_admin_create_and_list_tenants(
    client: httpx.AsyncClient, deps: Deps, admin_token: str
) -> None:
    headers = bearer(admin_token)
    created = await client.post(
        "/v1/admin/tenants",
        headers={**headers, **idem()},
        json={"slug": "acme-pay", "display_name": "Acme Pay"},
    )
    assert created.status_code == 201, created.text
    tenant = created.json()
    assert tenant["id"].startswith("ten_")
    assert tenant["status"] == "active"
    taken = await client.post(
        "/v1/admin/tenants",
        headers={**headers, **idem()},
        json={"slug": "acme-pay", "display_name": "Other"},
    )
    assert taken.status_code == 409
    assert taken.json()["code"] == "tenant_slug_taken"
    page1 = await client.get("/v1/admin/tenants", params={"limit": "1"}, headers=headers)
    assert page1.status_code == 200
    body1 = page1.json()
    assert len(body1["items"]) == 1
    assert body1["next_cursor"]
    page2 = await client.get(
        "/v1/admin/tenants", params={"limit": "1", "cursor": body1["next_cursor"]}, headers=headers
    )
    body2 = page2.json()
    assert body2["items"][0]["slug"] == "acme-pay"
    assert body2["next_cursor"] is None
    store = deps.store
    assert isinstance(store, MemoryStore)
    # D3: admin reads on the BYPASSRLS role are audited too, with no tenant data in details.
    audit = store.state.platform_audit
    assert [e.action for e in audit] == ["tenant.created", "tenants.listed", "tenants.listed"]
    assert [e.details for e in audit[1:]] == [
        {"count": 1, "paged": False},
        {"count": 1, "paged": True},
    ]
    assert {e.actor_type for e in audit} == {"staff"}
    bad_limit = await client.get("/v1/admin/tenants", params={"limit": "500"}, headers=headers)
    assert bad_limit.status_code == 400
    bad_cursor = await client.get("/v1/admin/tenants", params={"cursor": "%%%"}, headers=headers)
    assert bad_cursor.status_code == 400


async def test_health_and_readiness(client: httpx.AsyncClient, deps: Deps) -> None:
    health = await client.get("/healthz")
    assert health.json() == {"status": "ok", "service": "api", "version": "0.1.0"}
    ready = await client.get("/readyz")
    assert ready.json() == {"status": "ready", "checks": {"database": "ok", "redis": "ok"}}
    bus = deps.bus
    assert isinstance(bus, FakeBus)
    bus.healthy = False
    down = await client.get("/readyz")
    assert down.status_code == 503
    assert down.json()["code"] == "dependency_unavailable"


async def test_dev_oidc_endpoints(client: httpx.AsyncClient) -> None:
    jwks = await client.get("/dev-oidc/.well-known/jwks.json")
    assert jwks.json()["keys"][0]["kty"] == "RSA"
    token = await client.post(
        "/dev-oidc/token", json={"sub": "qa", "roles": ["platform_admin"]}, headers=idem()
    )
    access = token.json()["access_token"]
    listed = await client.get("/v1/admin/tenants", headers=bearer(access))
    assert listed.status_code == 200


def test_dev_oidc_refused_outside_dev() -> None:
    from onboardkit_core.settings import Settings

    deps = make_test_deps()
    deps.settings = Settings(
        env="prod",
        vault_api_secret="a" * 40,  # type: ignore[arg-type]
        session_jwt_secret="b" * 40,  # type: ignore[arg-type]
    )
    with pytest.raises(RuntimeError, match="DevOidc"):
        create_app(deps)


async def test_dev_staff_sign_in_body_from_web_reaches_review(client: httpx.AsyncClient) -> None:
    """The web dev sign-in posts {sub, roles, tenant_id} (apps/web/src/lib/devStaffLogin.ts); the
    tid claim is the dev stand-in for the IdP org, so the analyst gets the default tenant's queue."""
    body = {"sub": "idp|analyst-0001", "roles": ["analyst"], "tenant_id": "ten_default"}
    token = await client.post("/dev-oidc/token", json=body, headers=idem())
    assert token.status_code == 200
    queue = await client.get("/v1/review/cases", headers=bearer(token.json()["access_token"]))
    assert queue.status_code == 200
    no_tenant = await client.post(
        "/dev-oidc/token", json={"sub": "idp|analyst-0001", "roles": ["analyst"]}, headers=idem()
    )
    denied = await client.get("/v1/review/cases", headers=bearer(no_tenant.json()["access_token"]))
    assert denied.status_code == 403
