"""Vault DB access (SQLAlchemy Core, async). Table shapes mirror the vault section of
packages/contracts/db/schema.sql; the DDL itself (constraints, RLS, triggers) is the migration.

Every transaction is tenant-scoped: `tenant_tx` sets `app.tenant_id` (Postgres RLS) first. Tests
run the same code on SQLite, where RLS does not exist and `set_config` is skipped.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Integer,
    LargeBinary,
    MetaData,
    Table,
    Text,
    and_,
    select,
    text,
    update,
)
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from onboardkit_vault.audit import ZERO_HASH, RevealAuditEntry

metadata = MetaData()

tenant_keys = Table(
    "tenant_keys",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("key_version", Integer, primary_key=True),
    Column("kek_id", Text, nullable=False),
    Column("wrapped_key", LargeBinary),
    Column("status", Text, nullable=False, server_default="active"),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    ),
    Column("shredded_at", DateTime(timezone=True)),
)

subject_keys = Table(
    "subject_keys",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("subject_id", Text, primary_key=True),
    Column("tenant_key_version", Integer, nullable=False),
    Column("wrapped_key", LargeBinary),
    Column("status", Text, nullable=False, server_default="active"),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    ),
    Column("shredded_at", DateTime(timezone=True)),
)

secrets_table = Table(
    "secrets",
    metadata,
    Column("token", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False),
    Column("subject_id", Text, nullable=False),
    Column("field", Text, nullable=False),
    Column("ciphertext", LargeBinary, nullable=False),
    Column("nonce", LargeBinary, nullable=False),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    ),
)

reveal_audit = Table(
    "reveal_audit",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("seq", BigInteger().with_variant(Integer, "sqlite"), primary_key=True),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("operation", Text, nullable=False),
    Column("token", Text),
    Column("subject_id", Text),
    Column("field", Text),
    Column("purpose", Text, nullable=False),
    Column("vendor", Text),
    Column("caller_service", Text, nullable=False),
    Column("outcome", Text, nullable=False),
    Column("prev_hash", LargeBinary, nullable=False),
    Column("hash", LargeBinary, nullable=False, unique=True),
)

reveal_audit_heads = Table(
    "reveal_audit_heads",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("seq", BigInteger, nullable=False),
    Column("hash", LargeBinary, nullable=False),
    Column(
        "updated_at", DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    ),
)


def make_engine(url: str) -> AsyncEngine:
    if url.startswith("sqlite"):
        from sqlalchemy.pool import StaticPool

        return create_async_engine(url, poolclass=StaticPool)
    return create_async_engine(
        url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        connect_args={"server_settings": {"statement_timeout": "5000"}},
    )


@asynccontextmanager
async def tenant_tx(engine: AsyncEngine, tenant_id: str) -> AsyncIterator[AsyncConnection]:
    """One transaction with the RLS tenant context set (transaction-local)."""
    async with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            await conn.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id}
            )
        yield conn


def _insert_ignore(conn: AsyncConnection, table: Table) -> Any:
    dialect = postgresql if conn.dialect.name == "postgresql" else sqlite
    return dialect.insert(table)


@dataclass(frozen=True)
class KeyRow:
    version: int
    wrapped_key: bytes | None
    status: str


async def active_tenant_key(conn: AsyncConnection, tenant_id: str) -> KeyRow | None:
    row = (
        await conn.execute(
            select(tenant_keys.c.key_version, tenant_keys.c.wrapped_key, tenant_keys.c.status)
            .where(and_(tenant_keys.c.tenant_id == tenant_id, tenant_keys.c.status != "retired"))
            .order_by(tenant_keys.c.key_version.desc())
            .limit(1)
        )
    ).first()
    return KeyRow(row.key_version, row.wrapped_key, row.status) if row else None


async def insert_tenant_key(
    conn: AsyncConnection, tenant_id: str, version: int, kek_id: str, wrapped: bytes
) -> None:
    stmt = _insert_ignore(conn, tenant_keys).values(
        tenant_id=tenant_id,
        key_version=version,
        kek_id=kek_id,
        wrapped_key=wrapped,
        status="active",
    )
    await conn.execute(stmt.on_conflict_do_nothing())


async def subject_key(conn: AsyncConnection, tenant_id: str, subject_id: str) -> KeyRow | None:
    row = (
        await conn.execute(
            select(
                subject_keys.c.tenant_key_version, subject_keys.c.wrapped_key, subject_keys.c.status
            ).where(
                and_(subject_keys.c.tenant_id == tenant_id, subject_keys.c.subject_id == subject_id)
            )
        )
    ).first()
    return KeyRow(row.tenant_key_version, row.wrapped_key, row.status) if row else None


async def tenant_key_version(conn: AsyncConnection, tenant_id: str, version: int) -> KeyRow | None:
    row = (
        await conn.execute(
            select(
                tenant_keys.c.key_version, tenant_keys.c.wrapped_key, tenant_keys.c.status
            ).where(
                and_(tenant_keys.c.tenant_id == tenant_id, tenant_keys.c.key_version == version)
            )
        )
    ).first()
    return KeyRow(row.key_version, row.wrapped_key, row.status) if row else None


async def insert_subject_key(
    conn: AsyncConnection, tenant_id: str, subject_id: str, tenant_version: int, wrapped: bytes
) -> None:
    stmt = _insert_ignore(conn, subject_keys).values(
        tenant_id=tenant_id,
        subject_id=subject_id,
        tenant_key_version=tenant_version,
        wrapped_key=wrapped,
        status="active",
    )
    await conn.execute(stmt.on_conflict_do_nothing())


async def shred_subject_key(conn: AsyncConnection, tenant_id: str, subject_id: str) -> None:
    await conn.execute(
        update(subject_keys)
        .where(
            and_(
                subject_keys.c.tenant_id == tenant_id,
                subject_keys.c.subject_id == subject_id,
                subject_keys.c.status == "active",
            )
        )
        .values(wrapped_key=None, status="shredded", shredded_at=datetime.now(UTC))
    )


@dataclass(frozen=True)
class SecretRow:
    token: str
    subject_id: str
    field: str
    ciphertext: bytes
    nonce: bytes


async def insert_secret(conn: AsyncConnection, row: SecretRow, tenant_id: str) -> None:
    await conn.execute(
        secrets_table.insert().values(
            token=row.token,
            tenant_id=tenant_id,
            subject_id=row.subject_id,
            field=row.field,
            ciphertext=row.ciphertext,
            nonce=row.nonce,
        )
    )


async def get_secret(conn: AsyncConnection, tenant_id: str, token: str) -> SecretRow | None:
    # The tenant predicate duplicates RLS on purpose (defense in depth, and SQLite in tests).
    row = (
        await conn.execute(
            select(
                secrets_table.c.token,
                secrets_table.c.subject_id,
                secrets_table.c.field,
                secrets_table.c.ciphertext,
                secrets_table.c.nonce,
            ).where(and_(secrets_table.c.token == token, secrets_table.c.tenant_id == tenant_id))
        )
    ).first()
    return (
        SecretRow(row.token, row.subject_id, row.field, row.ciphertext, row.nonce) if row else None
    )


async def append_audit(
    conn: AsyncConnection,
    *,
    tenant_id: str,
    operation: str,
    purpose: str,
    caller_service: str,
    outcome: str,
    token: str | None = None,
    subject_id: str | None = None,
    field: str | None = None,
    vendor: str | None = None,
) -> RevealAuditEntry:
    """Append to the tenant's chain under a row lock on its head (created lazily at seq 0)."""
    await conn.execute(
        _insert_ignore(conn, reveal_audit_heads)
        .values(tenant_id=tenant_id, seq=0, hash=ZERO_HASH)
        .on_conflict_do_nothing()
    )
    head = (
        await conn.execute(
            select(reveal_audit_heads.c.seq, reveal_audit_heads.c.hash)
            .where(reveal_audit_heads.c.tenant_id == tenant_id)
            .with_for_update()
        )
    ).one()
    entry = RevealAuditEntry(
        tenant_id=tenant_id,
        seq=int(head.seq) + 1,
        occurred_at=datetime.now(UTC),
        operation=operation,  # type: ignore[arg-type]
        purpose=purpose,
        caller_service=caller_service,
        outcome=outcome,  # type: ignore[arg-type]
        token=token,
        subject_id=subject_id,
        field=field,
        vendor=vendor,
    )
    digest = entry.chain_hash(bytes(head.hash))
    await conn.execute(
        reveal_audit.insert().values(**vars(entry), prev_hash=bytes(head.hash), hash=digest)
    )
    await conn.execute(
        update(reveal_audit_heads)
        .where(reveal_audit_heads.c.tenant_id == tenant_id)
        .values(seq=entry.seq, hash=digest, updated_at=datetime.now(UTC))
    )
    return entry


async def verify_audit_chain(conn: AsyncConnection, tenant_id: str) -> bool:
    """Recompute every hash in seq order and compare with the stored rows and the head."""
    prev = ZERO_HASH
    expected_seq = 1
    rows = await conn.execute(
        select(reveal_audit)
        .where(reveal_audit.c.tenant_id == tenant_id)
        .order_by(reveal_audit.c.seq)
    )
    for row in rows:
        occurred = row.occurred_at
        if occurred.tzinfo is None:  # SQLite drops tzinfo; values are always written as UTC
            occurred = occurred.replace(tzinfo=UTC)
        entry = RevealAuditEntry(
            tenant_id=row.tenant_id,
            seq=row.seq,
            occurred_at=occurred,
            operation=row.operation,
            purpose=row.purpose,
            caller_service=row.caller_service,
            outcome=row.outcome,
            token=row.token,
            subject_id=row.subject_id,
            field=row.field,
            vendor=row.vendor,
        )
        if row.seq != expected_seq or bytes(row.prev_hash) != prev:
            return False
        digest = entry.chain_hash(prev)
        if bytes(row.hash) != digest:
            return False
        prev, expected_seq = digest, expected_seq + 1
    head = (
        await conn.execute(
            select(reveal_audit_heads.c.seq, reveal_audit_heads.c.hash).where(
                reveal_audit_heads.c.tenant_id == tenant_id
            )
        )
    ).first()
    if head is None:
        return expected_seq == 1
    return int(head.seq) == expected_seq - 1 and bytes(head.hash) == prev
