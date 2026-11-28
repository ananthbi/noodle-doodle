"""Migrations + RLS + append-only + audit chain against real Postgres (CI service container).

Requires TEST_DATABASE_URL pointing at a DISPOSABLE database as a superuser (the test drops and
recreates the public schema), e.g. postgresql+asyncpg://postgres:postgres@localhost:5432/onboardkit_test
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, create_async_engine

from onboardkit_core.audit import append_audit, verify_tenant_chain
from onboardkit_core.case_events import append_case_event
from onboardkit_core.db import set_tenant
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
    cfg = alembic_config()
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")  # downgrade works (dev only)...
    command.upgrade(cfg, "head")  # ...and the migration is re-runnable on a clean schema
    return URL


@pytest.fixture
async def engine(migrated: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(migrated)
    yield eng
    await eng.dispose()


async def as_app(conn: AsyncConnection, tenant_id: str | None) -> None:
    await conn.execute(text("SET LOCAL ROLE onboardkit_app"))
    if tenant_id is not None:
        await conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})


async def make_case(conn: AsyncConnection, tenant_id: str) -> str:
    mrc, case = new_id("mrc"), new_id("case")
    await conn.execute(
        text("INSERT INTO merchants (id, tenant_id) VALUES (:m, :t)"), {"m": mrc, "t": tenant_id}
    )
    await conn.execute(
        text("INSERT INTO cases (id, tenant_id, merchant_id) VALUES (:c, :t, :m)"),
        {"c": case, "t": tenant_id, "m": mrc},
    )
    return case


async def run_as_app(
    engine: AsyncEngine, tenant_id: str | None, sql: str, params: dict[str, str] | None = None
) -> None:
    async with engine.begin() as conn:
        await as_app(conn, tenant_id)
        await conn.execute(text(sql), params or {})


async def insert_case_in_context(engine: AsyncEngine, context: str, row_tenant: str) -> None:
    async with engine.begin() as conn:
        await as_app(conn, context)
        await make_case(conn, row_tenant)


async def make_tenant(engine: AsyncEngine) -> str:
    tid = new_id("ten")
    async with engine.begin() as conn:  # superuser: bypasses RLS
        await conn.execute(
            text("INSERT INTO tenants (id, slug, display_name) VALUES (:i, :s, 'Tenant B')"),
            {"i": tid, "s": f"t-{tid[-12:]}"},
        )
    return tid


async def test_default_tenant_seeded(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await as_app(conn, "ten_default")
        rows = (await conn.execute(text("SELECT id, slug FROM tenants"))).all()
    assert [tuple(r) for r in rows] == [("ten_default", "default")]


async def test_rls_denies_cross_tenant_reads_and_writes(engine: AsyncEngine) -> None:
    tenant_b = await make_tenant(engine)
    async with engine.begin() as conn:
        await as_app(conn, "ten_default")
        case_a = await make_case(conn, "ten_default")

    async with engine.begin() as conn:
        await as_app(conn, tenant_b)
        seen = (await conn.execute(text("SELECT id FROM cases WHERE id = :c"), {"c": case_a})).all()
        assert seen == []
        updated = await conn.execute(
            text("UPDATE cases SET status = 'live' WHERE id = :c"), {"c": case_a}
        )
        assert updated.rowcount == 0

    with pytest.raises(DBAPIError):  # WITH CHECK rejects writing another tenant's rows
        await insert_case_in_context(engine, tenant_b, "ten_default")

    async with engine.begin() as conn:
        await as_app(conn, None)  # no context: fail closed, matches nothing
        assert (await conn.execute(text("SELECT count(*) FROM cases"))).scalar_one() == 0
        assert (await conn.execute(text("SELECT count(*) FROM tenants"))).scalar_one() == 0


async def test_app_role_cannot_touch_platform_audit(engine: AsyncEngine) -> None:
    with pytest.raises(DBAPIError):
        await run_as_app(engine, "ten_default", "SELECT * FROM platform_audit_log")


async def test_case_events_append_only_and_seq(engine: AsyncEngine) -> None:
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(text("SET LOCAL ROLE onboardkit_app"))
        await set_tenant(session, "ten_default")
        case = await make_case(await session.connection(), "ten_default")
        e1 = await append_case_event(
            session, tenant_id="ten_default", case_id=case, type="profile.drafted",
            payload={"profile_revision": 1},
        )  # fmt: skip
        e2 = await append_case_event(
            session, tenant_id="ten_default", case_id=case, type="case.live",
            payload={"ttft_seconds": 12},
        )  # fmt: skip
    assert (e1.seq, e2.seq) == (1, 2)
    with pytest.raises(DBAPIError):
        await run_as_app(
            engine,
            "ten_default",
            "UPDATE case_events SET type = 'x.y' WHERE case_id = :c",
            {"c": case},
        )


async def test_audit_chain_append_verify_and_tamper(engine: AsyncEngine) -> None:
    tenant = await make_tenant(engine)
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(text("SET LOCAL ROLE onboardkit_app"))
        await set_tenant(session, tenant)
        for i in range(3):
            await append_audit(
                session, tenant_id=tenant, actor_type="system", actor_id="worker",
                action="check.completed", object_type="case", object_id=f"case_{i}",
                details={"i": i},
            )  # fmt: skip
        result = await verify_tenant_chain(session, tenant)
    assert result.ok
    assert result.checked == 3

    async with engine.begin() as conn:  # superuser simulates a DB-admin tamper
        await conn.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only"))
        await conn.execute(
            text("UPDATE audit_log SET details = '{\"i\": 99}' WHERE tenant_id = :t AND seq = 2"),
            {"t": tenant},
        )
        await conn.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only"))
    async with AsyncSession(engine) as session, session.begin():
        await set_tenant(session, tenant)
        tampered = await verify_tenant_chain(session, tenant)
    assert not tampered.ok
    assert tampered.broken_at_seq == 2


async def test_resolve_vendor_ref_without_tenant_context(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await as_app(conn, "ten_default")
        case = await make_case(conn, "ten_default")
        await conn.execute(
            text(
                "INSERT INTO payment_artifacts (id, tenant_id, case_id, provider, order_id, "
                "amount_minor, currency, approve_url, sandbox) VALUES "
                "(:i, 'ten_default', :c, 'paypal', :o, 100, 'USD', 'https://x.example', true)"
            ),
            {"i": new_id("pay"), "c": case, "o": f"ORD{case[-8:]}"},
        )
    async with engine.begin() as conn:
        await as_app(conn, None)
        row = (
            await conn.execute(
                text("SELECT tenant_id, case_id FROM resolve_vendor_ref('paypal', :o)"),
                {"o": f"ORD{case[-8:]}"},
            )
        ).one()
    assert tuple(row) == ("ten_default", case)
