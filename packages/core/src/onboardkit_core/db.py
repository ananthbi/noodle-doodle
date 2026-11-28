"""Async SQLAlchemy engine and tenant-scoped transactions.

Every tenant-scoped transaction runs `SELECT set_config('app.tenant_id', :tid, true)` first,
which is the bind-parameter-safe form of `SET LOCAL app.tenant_id = ...`: the setting lasts for
the current transaction only, so a pooled connection never carries a previous request's
tenant. RLS policies use
`current_setting('app.tenant_id', true)`, so a missing context matches no rows (fail closed).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from onboardkit_core.ids import is_valid_id
from onboardkit_core.tenancy import TenantContextError, current_tenant_id

SET_TENANT_SQL = text("SELECT set_config('app.tenant_id', :tid, true)")


def create_engine(
    url: str, *, pool_size: int = 10, statement_timeout_ms: int = 5000
) -> AsyncEngine:
    """Create an engine with a server-side statement timeout (engineering standards §6)."""
    connect_args: dict[str, object] = {}
    if url.startswith("postgresql+asyncpg"):
        connect_args["server_settings"] = {
            "statement_timeout": str(statement_timeout_ms),
            "application_name": "onboardkit",
        }
    kwargs: dict[str, object] = {"pool_pre_ping": True, "connect_args": connect_args}
    if not url.startswith("sqlite"):
        kwargs["pool_size"] = pool_size
    return create_async_engine(url, **kwargs)


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def set_tenant(session: AsyncSession, tenant_id: str) -> None:
    """Bind the RLS tenant for the session's current transaction."""
    if not is_valid_id("ten", tenant_id):
        raise TenantContextError("invalid tenant id")
    await session.execute(SET_TENANT_SQL, {"tid": tenant_id})


@asynccontextmanager
async def tenant_session(
    sessionmaker: async_sessionmaker[AsyncSession], tenant_id: str | None = None
) -> AsyncIterator[AsyncSession]:
    """Open a session + transaction bound to `tenant_id` (default: the current tenant context).

    Commits on success, rolls back on error.
    """
    tid = tenant_id if tenant_id is not None else current_tenant_id()
    async with sessionmaker() as session, session.begin():
        await set_tenant(session, tid)
        yield session


@asynccontextmanager
async def unscoped_session(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """A transaction with NO tenant context. Under RLS it sees no tenant rows; use only for
    SECURITY DEFINER lookups (`resolve_vendor_ref`) and the platform connection."""
    async with sessionmaker() as session, session.begin():
        yield session
