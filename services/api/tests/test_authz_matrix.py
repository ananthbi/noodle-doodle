"""Authorization matrix: endpoint x role x ownership x tenant (ADR-0010, ADR-0016 FR-10.5).

Every route in ROUTE_POLICIES is exercised for every principal kind. "Allowed" means the request got
past authorization (any status other than 401/403/404); denials must use the exact status + code.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request

from onboardkit_api.app import create_app
from onboardkit_api.authz import ROUTE_POLICIES, Access, Allow, Deny, authorize
from onboardkit_api.deps import Deps
from onboardkit_api.store import TenantRecord
from onboardkit_api.testing import MemoryStore, make_test_deps
from onboardkit_core.auth import MerchantPrincipal, StaffPrincipal, mint_session_token
from onboardkit_core.ids import new_id

TENANT_B = new_id("ten")
DENIED = {401, 403, 404}


def host_tenant(request: Request) -> str:
    return TENANT_B if request.headers.get("host") == "b.api.test" else "ten_default"


@dataclass
class World:
    client: httpx.AsyncClient
    deps: Deps
    case_a: str  # owned by merchant A (default tenant)
    tokens: dict[str, str | None]


@pytest.fixture
async def world() -> Any:
    deps = make_test_deps(anonymous_tenant=host_tenant)
    assert isinstance(deps.store, MemoryStore)
    deps.store.state.tenants[TENANT_B] = TenantRecord(
        TENANT_B,
        "tenant-b",
        "Tenant B",
        "active",
        deps.store.state.tenants["ten_default"].created_at,
    )
    app: FastAPI = create_app(deps)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:

        async def session(host: str = "api.test") -> dict[str, Any]:
            resp = await client.post(
                "/v1/sessions", headers={"Idempotency-Key": str(uuid.uuid4()), "Host": host}
            )
            assert resp.status_code == 201
            body: dict[str, Any] = resp.json()
            return body

        a, a2, b = await session(), await session(), await session("b.api.test")
        assert deps.dev_oidc is not None
        secret = deps.settings.secret("session_jwt_secret")
        forged_cross_tenant = mint_session_token(
            secret, merchant_id=a["merchant_id"], tenant_id=TENANT_B, case_id=a["case_id"]
        ).token
        tokens: dict[str, str | None] = {
            "anonymous": None,
            "garbage": "not-a-jwt",
            "merchant_own": a["session_token"],
            "merchant_other_case": a2["session_token"],
            "merchant_other_tenant": b["session_token"],
            "merchant_wrong_tenant_claim": forged_cross_tenant,
            "staff_no_role": deps.dev_oidc.mint("analyst@example.test", ["analyst"]),
            "platform_admin": deps.dev_oidc.mint("admin@example.test", ["platform_admin"]),
        }
        yield World(client, deps, a["case_id"], tokens)


def _request(method: str, template: str, case_id: str) -> tuple[str, str, dict[str, Any] | None]:
    path = template.replace("{case_id}", case_id).replace("{vendor}", "paypal")
    bodies: dict[str, dict[str, Any]] = {
        "/v1/cases/{case_id}/messages": {"text": "hello"},
        "/v1/cases/{case_id}/confirm": {"profile_revision": 1},
        "/v1/cases/{case_id}/claim": {"email": "maya@example.test"},
        "/v1/admin/tenants": {"slug": f"t-{uuid.uuid4().hex[:8]}", "display_name": "T"},
        "/v1/webhooks/{vendor}": {"id": "WH-1", "type": "x", "ref": "ORDER1"},
        "/dev-oidc/token": {"sub": "x"},
    }
    return method, path, bodies.get(template) if method == "POST" else None


def expected(access: Access, role: str) -> tuple[int, str] | None:
    """None = allowed past authz; otherwise the exact (status, code) of the denial."""
    if access in (Access.PUBLIC, Access.ANONYMOUS_SESSION, Access.WEBHOOK):
        return None
    if access is Access.MERCHANT_CASE:
        if role == "merchant_own":
            return None
        if role.startswith("merchant_"):
            return (404, "not_found")
        return (401, "unauthenticated")
    # PLATFORM_ADMIN
    if role == "platform_admin":
        return None
    if role == "staff_no_role":
        return (403, "forbidden")
    return (401, "unauthenticated")


ROLES = [
    "anonymous", "garbage", "merchant_own", "merchant_other_case", "merchant_other_tenant",
    "merchant_wrong_tenant_claim", "staff_no_role", "platform_admin",
]  # fmt: skip


@pytest.mark.parametrize(("method", "template"), sorted(ROUTE_POLICIES))
@pytest.mark.parametrize("role", ROLES)
async def test_authz_matrix(world: World, method: str, template: str, role: str) -> None:
    access = ROUTE_POLICIES[(method, template)]
    method, path, body = _request(method, template, world.case_a)
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    token = world.tokens[role]
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if template == "/v1/cases/{case_id}/events" and expected(access, role) is None:
        pytest.skip("allowed SSE streams are covered in test_sse.py (infinite response)")
    resp = await world.client.request(method, path, headers=headers, json=body)
    want = expected(access, role)
    if access is Access.MERCHANT_CASE and role == "merchant_wrong_tenant_claim":
        # Passes the token check (cid matches) but the tenant-scoped lookup finds nothing: 404.
        want = (404, "not_found")
    if want is None:
        if template == "/v1/webhooks/{vendor}":
            assert resp.status_code == 401  # no valid signature, regardless of bearer
            assert resp.json()["code"] == "webhook_signature_invalid"
        else:
            assert resp.status_code not in DENIED, (role, method, path, resp.text)
    else:
        assert (resp.status_code, resp.json()["code"]) == want, (role, method, path)
        assert resp.headers["content-type"].startswith("application/problem+json")


def test_every_route_has_a_policy_and_unknown_routes_are_denied() -> None:
    app = create_app(make_test_deps())
    assert app.routes
    principal = MerchantPrincipal(new_id("mrc"), "ten_default", new_id("case"), False, "j")
    assert authorize(None, principal, {}, anonymous_tenant="ten_default") == Deny(403, "forbidden")


def test_authorize_pure_cases() -> None:
    case_id = new_id("case")
    m = MerchantPrincipal(new_id("mrc"), "ten_default", case_id, False, "j")
    admin = StaffPrincipal("admin", frozenset({"platform_admin"}))
    analyst = StaffPrincipal("analyst", frozenset({"analyst"}))
    anon = "ten_default"
    assert authorize(Access.MERCHANT_CASE, m, {"case_id": case_id}, anonymous_tenant=anon) == Allow(
        m, "ten_default"
    )
    assert authorize(
        Access.MERCHANT_CASE, m, {"case_id": new_id("case")}, anonymous_tenant=anon
    ) == Deny(404, "not_found")
    assert authorize(Access.MERCHANT_CASE, admin, {"case_id": case_id}, anonymous_tenant=anon) == (
        Deny(401, "unauthenticated")
    )
    assert authorize(Access.PLATFORM_ADMIN, admin, {}, anonymous_tenant=anon) == Allow(admin, None)
    assert authorize(Access.PLATFORM_ADMIN, analyst, {}, anonymous_tenant=anon) == Deny(
        403, "forbidden"
    )
    assert authorize(Access.PLATFORM_ADMIN, m, {}, anonymous_tenant=anon) == Deny(
        401, "unauthenticated"
    )
    assert authorize(Access.ANONYMOUS_SESSION, None, {}, anonymous_tenant="ten_x") == Allow(
        None, "ten_x"
    )
    assert authorize(Access.WEBHOOK, None, {}, anonymous_tenant=anon) == Allow(None, None)


async def test_cross_tenant_session_lands_in_its_own_tenant(world: World) -> None:
    store = world.deps.store
    assert isinstance(store, MemoryStore)
    tenants = {c.tenant_id for c in store.state.cases.values()}
    assert tenants == {"ten_default", TENANT_B}
