"""The api on real Postgres: SqlStore under the RLS runtime role (CI service container).

Requires TEST_DATABASE_URL (superuser, DISPOSABLE database). Runtime connections switch to the
NOBYPASSRLS role `onboardkit_app` on connect, so RLS is genuinely enforced; the platform store uses
the superuser connection as a stand-in for the BYPASSRLS `onboardkit_platform` role.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from onboardkit_api.app import create_app
from onboardkit_api.store_sql import SqlStore
from onboardkit_api.testing import FakeWebhookSource, bearer, idem, make_test_deps
from onboardkit_core.audit import verify_tenant_chain
from onboardkit_core.db import create_sessionmaker, set_tenant
from onboardkit_core.ids import new_id

pytestmark = pytest.mark.integration
URL = os.environ.get("TEST_DATABASE_URL", "")


@pytest.fixture(scope="module")
def migrated() -> str:
    if not URL:
        pytest.skip("TEST_DATABASE_URL not set")
    import asyncio

    from alembic import command

    from onboardkit_core.migrate import alembic_config

    async def reset() -> None:
        engine = create_async_engine(URL)
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
        await engine.dispose()

    asyncio.run(reset())
    os.environ["MIGRATIONS_DATABASE_URL"] = URL
    command.upgrade(alembic_config(), "head")
    return URL


def app_role_engine(url: str) -> AsyncEngine:
    engine = create_async_engine(url)

    @event.listens_for(engine.sync_engine, "connect")
    def _as_app_role(dbapi_conn: Any, _record: Any) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("SET ROLE onboardkit_app")
        cursor.close()

    return engine


@pytest.fixture
async def env(migrated: str) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncEngine, Any]]:
    app_engine = app_role_engine(migrated)
    platform_engine = create_async_engine(migrated)
    deps = make_test_deps(webhook_sources={"paypal": FakeWebhookSource()})
    deps.store = SqlStore(create_sessionmaker(app_engine), create_sessionmaker(platform_engine))
    app = create_app(deps)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api.test"
    ) as client:
        yield client, platform_engine, deps
    await app_engine.dispose()
    await platform_engine.dispose()


async def test_full_merchant_flow_on_postgres(
    env: tuple[httpx.AsyncClient, AsyncEngine, Any],
) -> None:
    client, su, _deps = env
    key = idem()
    created = await client.post("/v1/sessions", headers=key)
    assert created.status_code == 201, created.text
    s = created.json()
    replay = await client.post("/v1/sessions", headers=key)
    assert (replay.status_code, replay.json()["code"]) == (409, "session_already_issued")
    assert "session_token" not in replay.text
    auth = bearer(s["session_token"])

    msg = await client.post(
        f"/v1/cases/{s['case_id']}/messages", headers={**auth, **idem()}, json={"text": "candles"}
    )
    assert msg.status_code == 202, msg.text

    async with su.begin() as conn:  # what the worker would write after drafting
        await conn.execute(
            text(
                "UPDATE cases SET status = 'awaiting_confirmation', profile = CAST(:p AS jsonb), "
                "profile_revision = 1 WHERE id = :c"
            ),
            {
                "p": json.dumps({"business_name": "Slow Burn", "channels": ["social"]}),
                "c": s["case_id"],
            },
        )
        await conn.execute(
            text(
                "INSERT INTO payment_artifacts (id, tenant_id, case_id, provider, order_id, "
                "amount_minor, currency, approve_url, sandbox) VALUES (:i, 'ten_default', :c, "
                "'paypal', 'ORDER1', 100, 'USD', 'https://pay.example/a', true)"
            ),
            {"i": new_id("pay"), "c": s["case_id"]},
        )
    confirm = await client.post(
        f"/v1/cases/{s['case_id']}/confirm",
        headers={**auth, **idem()},
        json={"profile_revision": 1, "edits": {"country": "US"}},
    )
    assert confirm.status_code == 202, confirm.text
    assert confirm.json()["profile_revision"] == 2

    claim = await client.post(
        f"/v1/cases/{s['case_id']}/claim",
        headers={**auth, **idem()},
        json={"email": "m@example.test"},
    )
    assert claim.json() == {"claim_status": "claimed"}

    hook = json.dumps({"id": "WH-1", "type": "PAYMENT.CAPTURE.COMPLETED", "ref": "ORDER1"}).encode()
    signed = {"x-test-signature": "valid", "content-type": "application/json"}
    assert (await client.post("/v1/webhooks/paypal", content=hook, headers=signed)).json() == {
        "status": "accepted"
    }
    assert (await client.post("/v1/webhooks/paypal", content=hook, headers=signed)).json() == {
        "status": "duplicate"
    }

    view = (await client.get(f"/v1/cases/{s['case_id']}", headers=auth)).json()
    assert view["status"] == "verifying"
    assert view["claimed"] is True
    assert view["profile"]["country"] == "US"
    assert view["payment"]["status"] == "link_created"

    async with AsyncSession(su) as session, session.begin():
        await set_tenant(session, "ten_default")
        result = await verify_tenant_chain(session, "ten_default")
    assert result.ok
    assert result.checked >= 4  # case.created, confirm_requested, claimed, webhook.received


async def test_cross_tenant_case_is_invisible(
    env: tuple[httpx.AsyncClient, AsyncEngine, Any],
) -> None:
    client, _su, deps = env
    assert deps.dev_oidc is not None
    admin = bearer(deps.dev_oidc.mint("admin", ["platform_admin"]))
    tenant = await client.post(
        "/v1/admin/tenants",
        headers={**admin, **idem()},
        json={"slug": f"t-{new_id('ten')[-8:]}", "display_name": "Tenant B"},
    )
    assert tenant.status_code == 201, tenant.text
    tenant_b = tenant.json()["id"]
    listed = await client.get("/v1/admin/tenants", headers=admin)
    assert any(t["id"] == tenant_b for t in listed.json()["items"])

    a = (await client.post("/v1/sessions", headers=idem())).json()
    from onboardkit_core.auth import mint_session_token

    forged = mint_session_token(
        deps.settings.secret("session_jwt_secret"),
        merchant_id=a["merchant_id"],
        tenant_id=tenant_b,
        case_id=a["case_id"],
    ).token
    resp = await client.get(f"/v1/cases/{a['case_id']}", headers=bearer(forged))
    assert resp.status_code == 404  # RLS hides tenant A's case from a tenant-B context
