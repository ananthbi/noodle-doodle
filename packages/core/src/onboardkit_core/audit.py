"""Tamper-evident audit log: per-tenant hash chains plus the platform chain (ADR-0012, ADR-0016).

    entry     = every audit column except prev_hash and hash
                (timestamps as RFC 3339 UTC with microseconds and a `Z` suffix, e.g.
                2026-11-27T10:00:00.000000Z)
    hash      = SHA-256( prev_hash || JCS(entry) )
    prev_hash = previous row's hash; 32 zero bytes for seq = 1

`details` holds ids and codes only: never PII, free text or vendor payloads.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from opentelemetry import trace
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from onboardkit_core.canonical_json import canonicalize
from onboardkit_core.models import (
    AuditChainHead,
    AuditLog,
    PlatformAuditChainHead,
    PlatformAuditLog,
)

ZERO_HASH = bytes(32)
ActorType = Literal["system", "merchant", "staff", "service"]

_tracer = trace.get_tracer("onboardkit_core.audit")


def rfc3339(ts: datetime) -> str:
    """Canonical timestamp form used inside hashed entries."""
    if ts.tzinfo is None:
        raise ValueError("audit timestamps must be timezone-aware")
    return ts.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """One tenant-chain entry (everything except prev_hash/hash)."""

    tenant_id: str
    seq: int
    occurred_at: datetime
    actor_type: ActorType
    actor_id: str
    action: str
    object_type: str
    object_id: str
    case_id: str | None = None
    bundle_hash: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)

    def canonical_fields(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "seq": self.seq,
            "occurred_at": rfc3339(self.occurred_at),
            "actor_type": self.actor_type,
            "actor_id": self.actor_id,
            "action": self.action,
            "object_type": self.object_type,
            "object_id": self.object_id,
            "case_id": self.case_id,
            "bundle_hash": self.bundle_hash,
            "details": dict(self.details),
        }


@dataclass(frozen=True, slots=True)
class PlatformAuditEntry:
    seq: int
    occurred_at: datetime
    actor_type: Literal["system", "staff", "service"]
    actor_id: str
    action: str
    object_type: str
    object_id: str
    target_tenant_id: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)

    def canonical_fields(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "occurred_at": rfc3339(self.occurred_at),
            "actor_type": self.actor_type,
            "actor_id": self.actor_id,
            "action": self.action,
            "object_type": self.object_type,
            "object_id": self.object_id,
            "target_tenant_id": self.target_tenant_id,
            "details": dict(self.details),
        }


def compute_hash(prev_hash: bytes, canonical_fields: Mapping[str, Any]) -> bytes:
    if len(prev_hash) != 32:
        raise ValueError("prev_hash must be 32 bytes")
    return hashlib.sha256(prev_hash + canonicalize(canonical_fields)).digest()


@dataclass(frozen=True, slots=True)
class ChainRow:
    """A stored row as read back for verification."""

    seq: int
    fields: Mapping[str, Any]
    prev_hash: bytes
    hash: bytes


@dataclass(frozen=True, slots=True)
class VerifyResult:
    ok: bool
    checked: int
    broken_at_seq: int | None = None
    reason: str | None = None


def verify_chain(rows: Iterable[ChainRow], head: tuple[int, bytes] | None = None) -> VerifyResult:
    """Recompute every hash in seq order; optionally check the stored chain head (seq, hash)."""
    expected_prev = ZERO_HASH
    expected_seq = 1
    checked = 0
    for row in rows:
        if row.seq != expected_seq:
            return VerifyResult(False, checked, row.seq, "seq_gap")
        if row.prev_hash != expected_prev:
            return VerifyResult(False, checked, row.seq, "prev_hash_mismatch")
        if compute_hash(row.prev_hash, row.fields) != row.hash:
            return VerifyResult(False, checked, row.seq, "hash_mismatch")
        expected_prev = row.hash
        expected_seq += 1
        checked += 1
    if head is not None:
        head_seq, head_hash = head
        if head_seq != checked or (checked == 0 and head_hash != ZERO_HASH):
            return VerifyResult(False, checked, head_seq, "head_mismatch")
        if checked and head_hash != expected_prev:
            return VerifyResult(False, checked, head_seq, "head_mismatch")
    return VerifyResult(True, checked)


# ---------------------------------------------------------------- database writers / readers


async def append_audit(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor_type: ActorType,
    actor_id: str,
    action: str,
    object_type: str,
    object_id: str,
    case_id: str | None = None,
    bundle_hash: str | None = None,
    details: Mapping[str, Any] | None = None,
    occurred_at: datetime | None = None,
) -> AuditLog:
    """Append to the tenant's chain inside the caller's transaction (tenant context must be set).

    Locks the chain head row FOR UPDATE so concurrent appends serialize; the head is created lazily
    (seq 0, zero hash) for tenants created after the initial migration.
    """
    with _tracer.start_as_current_span("audit.append", attributes={"audit.action": action}):
        await session.execute(
            text(
                "INSERT INTO audit_chain_heads (tenant_id, seq, hash) VALUES (:t, 0, :h) "
                "ON CONFLICT (tenant_id) DO NOTHING"
            ),
            {"t": tenant_id, "h": ZERO_HASH},
        )
        head = (
            await session.execute(
                select(AuditChainHead)
                .where(AuditChainHead.tenant_id == tenant_id)
                .with_for_update()
            )
        ).scalar_one()
        entry = AuditEntry(
            tenant_id=tenant_id,
            seq=head.seq + 1,
            occurred_at=occurred_at or datetime.now(UTC),
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            object_type=object_type,
            object_id=object_id,
            case_id=case_id,
            bundle_hash=bundle_hash,
            details=details or {},
        )
        digest = compute_hash(head.hash, entry.canonical_fields())
        row = AuditLog(
            tenant_id=tenant_id,
            seq=entry.seq,
            occurred_at=entry.occurred_at,
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            object_type=object_type,
            object_id=object_id,
            case_id=case_id,
            bundle_hash=bundle_hash,
            details=dict(entry.details),
            prev_hash=head.hash,
            hash=digest,
        )
        session.add(row)
        head.seq = entry.seq
        head.hash = digest
        head.updated_at = datetime.now(UTC)
        await session.flush()
        return row


async def append_platform_audit(
    session: AsyncSession,
    *,
    actor_type: Literal["system", "staff", "service"],
    actor_id: str,
    action: str,
    object_type: str,
    object_id: str,
    target_tenant_id: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> PlatformAuditLog:
    """Append to the platform chain (platform connection only)."""
    with _tracer.start_as_current_span(
        "audit.append_platform", attributes={"audit.action": action}
    ):
        await session.execute(
            text(
                "INSERT INTO platform_audit_chain_head (singleton, seq, hash) VALUES (true, 0, :h) "
                "ON CONFLICT (singleton) DO NOTHING"
            ),
            {"h": ZERO_HASH},
        )
        head = (
            await session.execute(select(PlatformAuditChainHead).with_for_update())
        ).scalar_one()
        entry = PlatformAuditEntry(
            seq=head.seq + 1,
            occurred_at=datetime.now(UTC),
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            object_type=object_type,
            object_id=object_id,
            target_tenant_id=target_tenant_id,
            details=details or {},
        )
        digest = compute_hash(head.hash, entry.canonical_fields())
        row = PlatformAuditLog(
            seq=entry.seq,
            occurred_at=entry.occurred_at,
            actor_type=entry.actor_type,
            actor_id=actor_id,
            action=action,
            object_type=object_type,
            object_id=object_id,
            target_tenant_id=target_tenant_id,
            details=dict(entry.details),
            prev_hash=head.hash,
            hash=digest,
        )
        session.add(row)
        head.seq = entry.seq
        head.hash = digest
        head.updated_at = datetime.now(UTC)
        await session.flush()
        return row


def chain_row_from_model(row: AuditLog) -> ChainRow:
    entry = AuditEntry(
        tenant_id=row.tenant_id,
        seq=row.seq,
        occurred_at=row.occurred_at,
        actor_type=row.actor_type,  # type: ignore[arg-type]  # DB CHECK guarantees the literal
        actor_id=row.actor_id,
        action=row.action,
        object_type=row.object_type,
        object_id=row.object_id,
        case_id=row.case_id,
        bundle_hash=row.bundle_hash,
        details=row.details,
    )
    return ChainRow(row.seq, entry.canonical_fields(), bytes(row.prev_hash), bytes(row.hash))


async def verify_tenant_chain(session: AsyncSession, tenant_id: str) -> VerifyResult:
    """Verify one tenant chain end to end (tenant context must be set). Used by the daily job and
    E2E."""
    with _tracer.start_as_current_span("audit.verify"):
        rows = (
            await session.execute(
                select(AuditLog).where(AuditLog.tenant_id == tenant_id).order_by(AuditLog.seq)
            )
        ).scalars()
        head = (
            await session.execute(
                select(AuditChainHead).where(AuditChainHead.tenant_id == tenant_id)
            )
        ).scalar_one_or_none()
        head_tuple = (head.seq, bytes(head.hash)) if head is not None else None
        return verify_chain((chain_row_from_model(r) for r in rows), head_tuple)
