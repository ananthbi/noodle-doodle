"""Vault against real Postgres (CI service container): migration, RLS isolation, append-only audit.

Needs VAULT_TEST_DATABASE_URL pointing at a disposable database as a superuser, e.g.
postgresql+asyncpg://postgres:postgres@localhost:5432/onboardkit_vault_test. The runtime path is
exercised as `onboardkit_vault_app` (NOBYPASSRLS) via SET ROLE, since superusers bypass RLS.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from onboardkit_providers.mocks import MockKyb, MockSanctions
from onboardkit_vault.crypto import LocalKek
from onboardkit_vault.service import VaultError, VaultService

pytestmark = pytest.mark.integration

URL = os.environ.get("VAULT_TEST_DATABASE_URL", "")
TENANT = "ten_default"
OTHER = "ten_0190f5b2-7c1e-7a00-8000-0000000000aa"
SUBJECT = "mrc_0190f5b2-7c1e-7a00-8000-000000000001"


async def _reset(admin: AsyncEngine) -> None:
    async with admin.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.execute(
            text(
                "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles "
                "WHERE rolname = 'onboardkit_vault_app') THEN "
                "CREATE ROLE onboardkit_vault_app NOLOGIN NOBYPASSRLS; "
                "END IF; END $$"
            )
        )
        await conn.execute(text("GRANT USAGE ON SCHEMA public TO onboardkit_vault_app"))


@pytest.fixture
async def app_engine() -> AsyncIterator[AsyncEngine]:
    if not URL:
        pytest.skip("VAULT_TEST_DATABASE_URL not set")
    admin = create_async_engine(URL)
    await _reset(admin)
    await admin.dispose()
    os.environ["MIGRATIONS_VAULT_DATABASE_URL"] = URL
    from onboardkit_vault.migrate import upgrade_head

    await asyncio.to_thread(upgrade_head)
    engine = create_async_engine(URL)

    @event.listens_for(engine.sync_engine, "connect")
    def _as_app_role(dbapi_conn: object, _: object) -> None:
        cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
        cursor.execute("SET ROLE onboardkit_vault_app")
        cursor.close()

    yield engine
    await engine.dispose()


async def test_roundtrip_rls_and_append_only(app_engine: AsyncEngine) -> None:
    svc = VaultService(
        app_engine, LocalKek(bytes(range(32))), sanctions=MockSanctions(), kyb=MockKyb()
    )
    token = await svc.tokenize(TENANT, SUBJECT, "email", "synthetic@example.com")
    assert await svc.reveal("api", TENANT, token, "merchant_self_view") == "synthetic@example.com"

    # Another tenant's context sees nothing (RLS), even with the right token.
    with pytest.raises(VaultError) as exc:
        await svc.reveal("api", OTHER, token, "merchant_self_view")
    assert exc.value.status == 404

    # No tenant context at all: RLS matches no rows (fail closed).
    async with app_engine.connect() as conn:
        count = (await conn.execute(text("SELECT count(*) FROM secrets"))).scalar_one()
    assert count == 0

    # reveal_audit is append-only (trigger + grants).
    async with app_engine.connect() as conn:
        await conn.execute(text("SELECT set_config('app.tenant_id', :t, false)"), {"t": TENANT})
        with pytest.raises(DBAPIError):
            await conn.execute(text("UPDATE reveal_audit SET outcome = 'denied'"))
        await conn.rollback()

    await svc.shred_subject("api", TENANT, SUBJECT)
    with pytest.raises(VaultError) as exc:
        await svc.reveal("api", TENANT, token, "merchant_self_view")
    assert exc.value.status == 410
    assert await svc.verify_audit(TENANT)
