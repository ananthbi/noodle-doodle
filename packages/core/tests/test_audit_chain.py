from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from onboardkit_core.audit import (
    ZERO_HASH,
    AuditEntry,
    ChainRow,
    PlatformAuditEntry,
    compute_hash,
    rfc3339,
    verify_chain,
)
from onboardkit_core.canonical_json import canonicalize

T0 = datetime(2026, 11, 27, 10, 0, 0, 123456, tzinfo=UTC)


def make_chain(n: int, tenant: str = "ten_default") -> list[ChainRow]:
    rows: list[ChainRow] = []
    prev = ZERO_HASH
    for i in range(1, n + 1):
        entry = AuditEntry(
            tenant_id=tenant,
            seq=i,
            occurred_at=T0 + timedelta(seconds=i),
            actor_type="system",
            actor_id="worker",
            action="check.completed",
            object_type="case",
            object_id=f"case_{i}",
            details={"check": "sanctions", "n": i},
        )
        fields = entry.canonical_fields()
        digest = compute_hash(prev, fields)
        rows.append(ChainRow(i, fields, prev, digest))
        prev = digest
    return rows


def test_empty_chain_verifies_with_zero_head() -> None:
    assert verify_chain([], (0, ZERO_HASH)).ok
    assert not verify_chain([], (0, b"\x01" * 32)).ok


def test_valid_chain_and_head() -> None:
    rows = make_chain(5)
    result = verify_chain(rows, (5, rows[-1].hash))
    assert result.ok
    assert result.checked == 5


def test_first_entry_uses_zero_prev_hash() -> None:
    rows = make_chain(1)
    assert rows[0].prev_hash == bytes(32)


def test_hash_is_sha256_of_prev_plus_jcs() -> None:
    import hashlib

    rows = make_chain(1)
    expected = hashlib.sha256(ZERO_HASH + canonicalize(rows[0].fields)).digest()
    assert rows[0].hash == expected


def test_tampered_details_detected() -> None:
    rows = make_chain(3)
    tampered = dict(rows[1].fields)
    tampered["details"] = {"check": "sanctions", "n": 999}
    rows[1] = replace(rows[1], fields=tampered)
    result = verify_chain(rows)
    assert not result.ok
    assert result.broken_at_seq == 2
    assert result.reason == "hash_mismatch"


def test_deleted_row_detected_as_gap() -> None:
    rows = make_chain(4)
    del rows[1]
    result = verify_chain(rows)
    assert not result.ok
    assert result.reason == "seq_gap"


def test_relinked_row_detected() -> None:
    rows = make_chain(3)
    rows[2] = replace(rows[2], prev_hash=b"\x02" * 32)
    assert verify_chain(rows).reason == "prev_hash_mismatch"


def test_truncated_tail_detected_by_head() -> None:
    rows = make_chain(4)
    head = (4, rows[-1].hash)
    result = verify_chain(rows[:3], head)
    assert not result.ok
    assert result.reason == "head_mismatch"


def test_head_hash_mismatch_detected() -> None:
    rows = make_chain(2)
    assert verify_chain(rows, (2, b"\x03" * 32)).reason == "head_mismatch"


def test_rfc3339_requires_timezone_and_uses_z() -> None:
    assert rfc3339(T0) == "2026-11-27T10:00:00.123456Z"
    import pytest

    with pytest.raises(ValueError, match="timezone"):
        rfc3339(datetime(2026, 1, 1))  # noqa: DTZ001 - deliberately naive


def test_compute_hash_rejects_bad_prev() -> None:
    import pytest

    with pytest.raises(ValueError, match="32 bytes"):
        compute_hash(b"short", {})


def test_platform_entry_fields() -> None:
    entry = PlatformAuditEntry(
        seq=1,
        occurred_at=T0,
        actor_type="staff",
        actor_id="auth0|abc",
        action="tenant.created",
        object_type="tenant",
        object_id="ten_x",
        target_tenant_id=None,
    )
    fields = entry.canonical_fields()
    assert set(fields) == {
        "seq", "occurred_at", "actor_type", "actor_id", "action", "object_type", "object_id",
        "target_tenant_id", "details",
    }  # fmt: skip


@given(n=st.integers(min_value=1, max_value=12), data=st.data())
def test_any_single_field_tamper_is_detected(n: int, data: st.DataObject) -> None:
    rows = make_chain(n)
    idx = data.draw(st.integers(min_value=0, max_value=n - 1))
    key = data.draw(st.sampled_from(["actor_id", "action", "object_id", "occurred_at"]))
    fields = dict(rows[idx].fields)
    fields[key] = str(fields[key]) + "x"
    rows[idx] = replace(rows[idx], fields=fields)
    result = verify_chain(rows, None)
    assert not result.ok
    assert result.broken_at_seq == idx + 1
