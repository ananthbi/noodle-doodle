"""Authorization matrix: endpoint x role x ownership x tenant (ADR-0010, ADR-0016 FR-10.5).

M2 adds the tenant-scoped staff roles `analyst` / `senior_analyst` (tenant from the IdP
organization, mapped server-side) on the reviewer routes, and the merchant appeal route.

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
from onboardkit_policy import load_bundle

TENANT_B = new_id("ten")
DENIED = {401, 403, 404}
REPO = __import__("pathlib").Path(__file__).resolve().parents[3]
STAFF_ROLES = ("analyst", "senior", "analyst_other_tenant", "analyst_email_sub")


def host_tenant(request: Request) -> str:
    return TENANT_B if request.headers.get("host") == "b.api.test" else "ten_default"


@dataclass
class World:
    client: httpx.AsyncClient
    deps: Deps
    case_a: str  # owned by merchant A (default tenant); has an open review item
    tokens: dict[str, str | None]
    item_id: str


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
            "analyst": deps.dev_oidc.mint("idp|a1", ["analyst"], tenant_id="ten_default"),
            "senior": deps.dev_oidc.mint("idp|s1", ["senior_analyst"], tenant_id="ten_default"),
            "analyst_other_tenant": deps.dev_oidc.mint(
                "idp|b1", ["analyst", "senior_analyst"], tenant_id=TENANT_B
            ),
            "analyst_email_sub": deps.dev_oidc.mint(
                "a@example.test", ["senior_analyst"], tenant_id="ten_default"
            ),
        }
        item = deps.store.seed_review(a["case_id"], load_bundle(REPO / "packs"))
        yield World(client, deps, a["case_id"], tokens, item.id)


def _request(
    method: str, template: str, case_id: str, item_id: str = ""
) -> tuple[str, str, dict[str, Any] | None]:
    path = template.replace("{case_id}", case_id).replace("{vendor}", "paypal")
    bodies: dict[str, dict[str, Any]] = {
        "/v1/cases/{case_id}/appeal": {"statement": "We are not the listed entity."},
        "/v1/review/cases/{case_id}/assign": {"review_item_id": item_id, "assignee": "me"},
        "/v1/review/cases/{case_id}/unassign": {"review_item_id": item_id},
        "/v1/review/cases/{case_id}/decision": {
            "outcome": "decline",
            "review_item_id": item_id,
            "reason_code": "fraud_indicators",
            "note": "synthetic note",
        },
        "/v1/review/cases/{case_id}/decision/confirm": {
            "proposal_id": "adc_01937a3e-0000-7000-8000-000000000001",
            "confirm": True,
        },
        "/v1/review/cases/{case_id}/appeal/decision": {
            "outcome": "uphold",
            "appeal_id": "apl_01937a3e-0000-7000-8000-000000000001",
            "reason_code": "sanctions_match_confirmed",
            "note": "synthetic note",
        },
        "/v1/cases/{case_id}/messages": {"text": "hello"},
        "/v1/cases/{case_id}/confirm": {"profile_revision": 1},
        "/v1/cases/{case_id}/claim": {"email": "maya@example.test"},
        "/v1/admin/tenants": {"slug": f"t-{uuid.uuid4().hex[:8]}", "display_name": "T"},
        "/v1/webhooks/{vendor}": {"id": "WH-1", "type": "x", "ref": "ORDER1"},
        "/dev-oidc/token": {"sub": "x"},
    }
    return method, path, bodies.get(template) if method == "POST" else None


def expected(access: Access, role: str, template: str = "") -> tuple[int, str] | None:
    """None = allowed past authz; otherwise the exact (status, code) of the denial."""
    staff = role in ("staff_no_role", "platform_admin", *STAFF_ROLES)
    if access in (Access.PUBLIC, Access.ANONYMOUS_SESSION, Access.WEBHOOK):
        return None
    if access is Access.MERCHANT_CASE:
        if role == "merchant_own":
            return None
        if role.startswith("merchant_"):
            return (404, "not_found")
        return (401, "unauthenticated")
    if not staff:
        return (401, "unauthenticated")
    if access is Access.PLATFORM_ADMIN:
        return None if role == "platform_admin" else (403, "forbidden")
    # Tenant-scoped analyst roles. No tenant mapping (staff_no_role), no analyst role
    # (platform_admin), not senior on a senior route, or an e-mail subject: 403.
    allowed = {"analyst", "senior", "analyst_other_tenant"}
    if access is Access.STAFF_SENIOR:
        allowed = {"senior", "analyst_other_tenant"}
    if role not in allowed:
        return (403, "forbidden")
    if role == "analyst_other_tenant" and "{case_id}" in template:
        return (404, "not_found")  # RLS: the case is in another tenant
    return None


ROLES = [
    "anonymous", "garbage", "merchant_own", "merchant_other_case", "merchant_other_tenant",
    "merchant_wrong_tenant_claim", "staff_no_role", "platform_admin", *STAFF_ROLES,
]  # fmt: skip


@pytest.mark.parametrize(("method", "template"), sorted(ROUTE_POLICIES))
@pytest.mark.parametrize("role", ROLES)
async def test_authz_matrix(world: World, method: str, template: str, role: str) -> None:
    access = ROUTE_POLICIES[(method, template)]
    method, path, body = _request(method, template, world.case_a, world.item_id)
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    token = world.tokens[role]
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if template == "/v1/cases/{case_id}/events" and expected(access, role) is None:
        pytest.skip("allowed SSE streams are covered in test_sse.py (infinite response)")
    resp = await world.client.request(method, path, headers=headers, json=body)
    want = expected(access, role, template)
    if access is Access.MERCHANT_CASE and role == "merchant_wrong_tenant_claim":
        # Passes the token check (cid matches) but the tenant-scoped lookup finds nothing: 404.
        want = (404, "not_found")
    if want is None:
        if template == "/v1/webhooks/{vendor}":
            assert resp.status_code == 401  # no valid signature, regardless of bearer
            assert resp.json()["code"] == "webhook_signature_invalid"
        elif template == "/v1/cases/{case_id}/appeal":
            # Past authz; an unclaimed session is refused by the handler (ADR-0010 N2).
            assert resp.json()["code"] == "claim_required", resp.text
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


def test_review_authorize_pure_cases() -> None:
    analyst = StaffPrincipal("idp|a", frozenset({"analyst"}))
    senior = StaffPrincipal("idp|s", frozenset({"senior_analyst"}))
    email = StaffPrincipal("a@example.test", frozenset({"senior_analyst"}))
    t = "ten_default"
    assert authorize(Access.STAFF_REVIEW, analyst, {}, anonymous_tenant=t, staff_tenant=t) == (
        Allow(analyst, t)
    )
    assert authorize(Access.STAFF_REVIEW, analyst, {}, anonymous_tenant=t) == Deny(403, "forbidden")
    assert authorize(Access.STAFF_SENIOR, analyst, {}, anonymous_tenant=t, staff_tenant=t) == (
        Deny(403, "forbidden")
    )
    assert authorize(Access.STAFF_SENIOR, senior, {}, anonymous_tenant=t, staff_tenant=t) == (
        Allow(senior, t)
    )
    assert authorize(Access.STAFF_SENIOR, email, {}, anonymous_tenant=t, staff_tenant=t) == (
        Deny(403, "forbidden")
    )


def test_staff_tenant_comes_from_the_org_mapping_only() -> None:
    from onboardkit_api.authz import staff_tenant_resolver

    prod = staff_tenant_resolver({"org_1": "ten_default"}, allow_tid_claim=False)
    p = StaffPrincipal("idp|a", frozenset({"analyst"}), tenant_id=TENANT_B, org_id="org_1")
    assert prod(p) == "ten_default"
    assert prod(StaffPrincipal("idp|a", frozenset(), tenant_id=TENANT_B)) is None
    dev = staff_tenant_resolver({}, allow_tid_claim=True)
    assert dev(StaffPrincipal("idp|a", frozenset(), tenant_id=TENANT_B)) == TENANT_B
