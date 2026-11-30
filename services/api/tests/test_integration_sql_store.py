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


async def test_review_queue_decision_and_appeal_on_postgres(
    env: tuple[httpx.AsyncClient, AsyncEngine, Any],
) -> None:
    """M2 tables under RLS: queue, evidence pack, assign, analyst decline, appeal statement and
    senior uphold, all through the api against migration 0002."""
    from datetime import UTC, datetime, timedelta
    from pathlib import Path

    from onboardkit_policy import load_bundle

    client, su, deps = env
    bundle = load_bundle(Path(__file__).resolve().parents[3] / "packs")  # noqa: ASYNC240
    s = (await client.post("/v1/sessions", headers=idem())).json()
    case_id = s["case_id"]
    dec_id, item_id = new_id("dec"), new_id("rvw")
    now = datetime.now(UTC)
    profile = {
        "business_name": "Synthetic Co",
        "industry_id": "retail_goods",
        "industry_confidence": 0.9,
        "segment": "sole_prop",
        "country": "US",
        "channels": ["website"],
    }
    async with su.begin() as conn:  # what the worker writes at pin + T3
        await conn.execute(
            text(
                "INSERT INTO policy_bundles (tenant_id, bundle_hash, bundle_version, "
                "canonical_json) VALUES ('ten_default', :h, :v, :j)"
            ),
            {"h": bundle.hash, "v": bundle.version, "j": bundle.canonical_json()},
        )
        await conn.execute(
            text(
                "UPDATE cases SET status = 'in_review', profile = CAST(:p AS jsonb), "
                "profile_revision = 1, profile_confirmed_revision = 1, "
                "profile_confirmed_at = now(), bundle_hash = :h, bundle_version = :v WHERE id = :c"
            ),
            {"p": json.dumps(profile), "h": bundle.hash, "v": bundle.version, "c": case_id},
        )
        await conn.execute(
            text(
                "INSERT INTO decisions (id, tenant_id, case_id, tier, risk_score, template_id, "
                "bundle_hash, bundle_version, decided_by_kind, decided_by, inputs, inputs_sha256) "
                "VALUES (:d, 'ten_default', :c, 'T3_REVIEW', 40, 'decision.t3_review', :h, :v, "
                "'policy_engine', 'policy_engine', '{}'::jsonb, :sha)"
            ),
            {"d": dec_id, "c": case_id, "h": bundle.hash, "v": bundle.version, "sha": "0" * 64},
        )
        await conn.execute(
            text(
                "INSERT INTO review_queue (id, tenant_id, case_id, kind, opened_decision_id, "
                "industry_id, region_id, country, segment, opened_at, due_at) VALUES (:i, "
                "'ten_default', :c, 'review', :d, 'retail_goods', 'na', 'US', 'sole_prop', "
                ":o, :due)"
            ),
            {"i": item_id, "c": case_id, "d": dec_id, "o": now, "due": now + timedelta(hours=24)},
        )
    assert deps.dev_oidc is not None
    analyst = bearer(deps.dev_oidc.mint("idp|a1", ["analyst"], tenant_id="ten_default"))
    senior = bearer(deps.dev_oidc.mint("idp|s1", ["senior_analyst"], tenant_id="ten_default"))

    queue = (await client.get("/v1/review/cases?assignee=unassigned", headers=analyst)).json()
    assert item_id in [i["review_item_id"] for i in queue["items"]]
    pack = await client.get(f"/v1/review/cases/{case_id}", headers=analyst)
    assert pack.status_code == 200, pack.text
    assert pack.json()["approval_options"]["tier"] == "T2_CONDITIONAL"
    assigned = await client.post(
        f"/v1/review/cases/{case_id}/assign",
        headers={**analyst, **idem()},
        json={"review_item_id": item_id, "assignee": "me"},
    )
    assert assigned.status_code == 200, assigned.text
    declined = await client.post(
        f"/v1/review/cases/{case_id}/decision",
        headers={**analyst, **idem()},
        json={
            "outcome": "decline",
            "review_item_id": item_id,
            "reason_code": "fraud_indicators",
            "note": "synthetic note",
        },
    )
    assert declined.status_code == 200, declined.text
    human_decline = declined.json()["decision_id"]

    # The worker opens the appeal of the analyst decline (Balaji 2026-11-30).
    apl, item2 = new_id("apl"), new_id("rvw")
    async with su.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO appeals (id, tenant_id, case_id, appealed_decision_id, "
                "sla_business_days, opened_at, due_at) VALUES (:a, 'ten_default', :c, :d, 5, "
                ":o, :due)"
            ),
            {"a": apl, "c": case_id, "d": human_decline, "o": now, "due": now + timedelta(days=7)},
        )
        await conn.execute(
            text(
                "INSERT INTO review_queue (id, tenant_id, case_id, kind, opened_decision_id, "
                "appeal_id, industry_id, region_id, country, segment, opened_at, due_at) VALUES "
                "(:i, 'ten_default', :c, 'appeal', :d, :a, 'retail_goods', 'na', 'US', "
                "'sole_prop', :o, :due)"
            ),
            {"i": item2, "c": case_id, "d": human_decline, "a": apl, "o": now,
             "due": now + timedelta(days=7)},
        )  # fmt: skip
        await conn.execute(
            # A claimed merchant must have a tokenized email (merchants CHECK); synthetic token id.
            text("UPDATE merchants SET email_token = :t, claimed_at = now() WHERE id = :m"),
            {"m": s["merchant_id"], "t": new_id("tok")},
        )
    stmt = await client.post(
        f"/v1/cases/{case_id}/appeal",
        headers={**bearer(s["session_token"]), **idem()},
        json={"statement": "We are a different company."},
    )
    assert stmt.status_code == 202, stmt.text
    await client.post(
        f"/v1/review/cases/{case_id}/assign",
        headers={**senior, **idem()},
        json={"review_item_id": item2, "assignee": "me"},
    )
    upheld = await client.post(
        f"/v1/review/cases/{case_id}/appeal/decision",
        headers={**senior, **idem()},
        json={
            "outcome": "uphold",
            "appeal_id": apl,
            "reason_code": "prohibited_activity_confirmed",
            "note": "synthetic",
        },
    )
    assert upheld.status_code == 200, upheld.text
    async with su.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT tier, decided_by_kind FROM decisions WHERE case_id = :c "
                    "ORDER BY created_at"
                ),
                {"c": case_id},
            )
        ).all()
    assert [tuple(r) for r in rows] == [
        ("T3_REVIEW", "policy_engine"),
        ("DECLINE", "analyst"),
        ("DECLINE", "analyst"),
    ]
