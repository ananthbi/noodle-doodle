"""Vault use cases on SQLite (no Postgres): crypto, audit, purpose allowlist, forward, shred."""

from __future__ import annotations

import contextlib
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from onboardkit_providers.errors import VendorTimeoutError
from onboardkit_providers.mocks import MockKyb, MockSanctions
from onboardkit_providers.models import ScreeningSubject
from onboardkit_vault import db
from onboardkit_vault.crypto import LocalKek
from onboardkit_vault.service import VaultError, VaultService

KEK = bytes(range(32))
TENANT = "ten_default"
OTHER = "ten_0190f5b2-7c1e-7a00-8000-0000000000aa"
SUBJECT = "mrc_0190f5b2-7c1e-7a00-8000-000000000001"
SUBJECT_2 = "mrc_0190f5b2-7c1e-7a00-8000-000000000002"
EMAIL = "maya.synthetic@example.com"


async def audit_rows(engine: AsyncEngine, tenant: str = TENANT) -> list[Any]:
    async with engine.connect() as conn:
        result = await conn.execute(
            select(db.reveal_audit)
            .where(db.reveal_audit.c.tenant_id == tenant)
            .order_by(db.reveal_audit.c.seq)
        )
        return list(result)


async def test_tokenize_reveal_roundtrip_and_storage(
    service: VaultService, engine: AsyncEngine
) -> None:
    token = await service.tokenize(TENANT, SUBJECT, "email", EMAIL)
    assert token.startswith("tok_")
    assert await service.reveal("api", TENANT, token, "merchant_notification") == EMAIL
    async with engine.connect() as conn:
        secret = (await conn.execute(select(db.secrets_table))).one()
        keys = (await conn.execute(select(db.tenant_keys))).one()
        subj = (await conn.execute(select(db.subject_keys))).one()
    assert EMAIL.encode() not in secret.ciphertext
    assert len(secret.nonce) == 12
    assert (keys.kek_id, keys.key_version, keys.status) == ("dev-local", 1, "active")
    assert subj.status == "active"
    [row] = await audit_rows(engine)
    assert (row.operation, row.outcome, row.caller_service, row.field) == (
        "reveal",
        "allowed",
        "api",
        "email",
    )
    assert EMAIL not in repr(row)
    # Second subject reuses the tenant key; each subject gets its own data key.
    await service.tokenize(TENANT, SUBJECT_2, "email", EMAIL)
    async with engine.connect() as conn:
        assert len((await conn.execute(select(db.tenant_keys))).all()) == 1
        wrapped = [r.wrapped_key for r in await conn.execute(select(db.subject_keys))]
    assert len(set(wrapped)) == 2


@pytest.mark.parametrize(
    ("caller", "purpose"),
    [("worker", "merchant_self_view"), ("api", "vendor_submission"), ("api", "marketing")],
)
async def test_purpose_allowlist_denies_and_audits(
    service: VaultService, engine: AsyncEngine, caller: str, purpose: str
) -> None:
    token = await service.tokenize(TENANT, SUBJECT, "email", EMAIL)
    with pytest.raises(VaultError) as exc:
        await service.reveal(caller, TENANT, token, purpose)
    assert (exc.value.status, exc.value.code) == (403, "purpose_not_allowed")
    [row] = await audit_rows(engine)
    assert (row.outcome, row.purpose, row.subject_id) == ("denied", purpose, None)


async def test_unknown_and_cross_tenant_tokens(service: VaultService, engine: AsyncEngine) -> None:
    token = await service.tokenize(TENANT, SUBJECT, "email", EMAIL)
    with pytest.raises(VaultError) as exc:
        await service.reveal("api", OTHER, token, "merchant_self_view")
    assert exc.value.status == 404
    with pytest.raises(VaultError):
        await service.reveal(
            "api", TENANT, "tok_0190f5b2-7c1e-7a00-8000-00000000dead", "merchant_self_view"
        )
    assert [r.outcome for r in await audit_rows(engine, OTHER)] == ["not_found"]
    assert [r.outcome for r in await audit_rows(engine)] == ["not_found"]


async def test_swapped_ciphertext_fails_closed(service: VaultService, engine: AsyncEngine) -> None:
    a = await service.tokenize(TENANT, SUBJECT, "email", EMAIL)
    b = await service.tokenize(TENANT, SUBJECT, "tax_id", "000000001")
    async with engine.begin() as conn:
        row_a = (
            await conn.execute(select(db.secrets_table).where(db.secrets_table.c.token == a))
        ).one()
        await conn.execute(
            update(db.secrets_table)
            .where(db.secrets_table.c.token == b)
            .values(ciphertext=row_a.ciphertext, nonce=row_a.nonce)
        )
    with pytest.raises(VaultError) as exc:
        await service.reveal("worker", TENANT, b, "vendor_submission")
    assert exc.value.status == 404


async def test_wrong_kek_cannot_read(engine: AsyncEngine) -> None:
    good = VaultService(engine, LocalKek(KEK), sanctions=MockSanctions(), kyb=MockKyb())
    token = await good.tokenize(TENANT, SUBJECT, "email", EMAIL)
    evil = VaultService(engine, LocalKek(bytes(32)), sanctions=MockSanctions(), kyb=MockKyb())
    with pytest.raises(VaultError) as exc:
        await evil.reveal("api", TENANT, token, "merchant_self_view")
    assert (exc.value.status, exc.value.code) == (500, "key_unavailable")


async def test_crypto_shred(service: VaultService, engine: AsyncEngine) -> None:
    token = await service.tokenize(TENANT, SUBJECT, "email", EMAIL)
    other = await service.tokenize(TENANT, SUBJECT_2, "email", EMAIL)
    await service.shred_subject("api", TENANT, SUBJECT)
    with pytest.raises(VaultError) as exc:
        await service.reveal("api", TENANT, token, "merchant_self_view")
    assert (exc.value.status, exc.value.code) == (410, "subject_shredded")
    with pytest.raises(VaultError) as exc:
        await service.tokenize(TENANT, SUBJECT, "email", EMAIL)
    assert exc.value.status == 410
    assert (
        await service.reveal("api", TENANT, other, "merchant_self_view") == EMAIL
    )  # others intact
    await service.shred_subject("api", TENANT, SUBJECT)  # idempotent
    with pytest.raises(VaultError) as exc:
        await service.shred_subject("api", TENANT, "mrc_0190f5b2-7c1e-7a00-8000-0000000000ff")
    assert exc.value.status == 404
    async with engine.connect() as conn:
        subj = (
            await conn.execute(
                select(db.subject_keys).where(db.subject_keys.c.subject_id == SUBJECT)
            )
        ).one()
    assert (subj.wrapped_key, subj.status) == (None, "shredded")
    assert subj.shredded_at is not None
    outcomes = [(r.operation, r.outcome) for r in await audit_rows(engine)]
    assert ("shred_subject", "allowed") in outcomes
    assert ("reveal", "shredded") in outcomes
    assert ("shred_subject", "shredded") in outcomes
    assert ("shred_subject", "not_found") in outcomes
    assert await service.verify_audit(TENANT)


async def test_tenant_shredded(service: VaultService, engine: AsyncEngine) -> None:
    token = await service.tokenize(TENANT, SUBJECT, "email", EMAIL)
    async with engine.begin() as conn:
        await conn.execute(update(db.tenant_keys).values(wrapped_key=None, status="shredded"))
    with pytest.raises(VaultError) as exc:
        await service.reveal("api", TENANT, token, "merchant_self_view")
    assert exc.value.status == 410
    with pytest.raises(VaultError) as exc:
        await service.tokenize(TENANT, SUBJECT_2, "email", EMAIL)
    assert exc.value.code == "tenant_shredded"


async def test_forward_sanctions_strips_pii(service: VaultService, engine: AsyncEngine) -> None:
    name = await service.tokenize(TENANT, SUBJECT, "business_name", "Volkov Trading Synthetic LLC")
    resp = await service.forward(
        "worker",
        TENANT,
        "opensanctions",
        "screen",
        {"name": name},
        {"entity_type": "company", "country": "US"},
    )
    assert resp == {
        "check": "sanctions",
        "status": "review",
        "provider": "mock",
        "match_score": 0.97,
        "secondary_attribute_match": True,
        "reason_code": None,
        "error_code": None,
    }
    [row] = await audit_rows(engine)
    assert (row.operation, row.vendor, row.purpose, row.outcome) == (
        "forward",
        "opensanctions",
        "sanctions_screening",
        "allowed",
    )
    clean = await service.tokenize(TENANT, SUBJECT, "business_name", "Maya's Slow Burn")
    ok = await service.forward(
        "worker", TENANT, "opensanctions", "screen", {"name": clean}, {"entity_type": "company"}
    )
    assert (ok["status"], ok["match_score"]) == ("pass", 0.0)


async def test_forward_kyb(service: VaultService) -> None:
    legal = await service.tokenize(TENANT, SUBJECT, "legal_name", "Synthetic Candles LLC")
    tin = await service.tokenize(TENANT, SUBJECT, "tax_id", "000000001")
    ref = await service.forward(
        "worker",
        TENANT,
        "middesk",
        "verify",
        {"legal_name": legal, "tin": tin},
        {"external_id": "case_0190f5b2-7c1e-7a00-8000-000000000001", "state": "TX"},
    )
    assert set(ref) == {"id", "status"}


@pytest.mark.parametrize(
    ("vendor", "op", "tokens", "params", "code"),
    [
        (
            "opensanctions",
            "match",
            {"name": "T"},
            {"entity_type": "company"},
            "forward_not_allowed",
        ),
        ("evilcorp", "exfiltrate", {"name": "T"}, {}, "forward_not_allowed"),
        (
            "opensanctions",
            "screen",
            {"email": "T"},
            {"entity_type": "company"},
            "forward_tokens_invalid",
        ),
        ("opensanctions", "screen", {}, {"entity_type": "company"}, "forward_tokens_invalid"),
        (
            "opensanctions",
            "screen",
            {"name": "T"},
            {"entity_type": "alien"},
            "forward_params_invalid",
        ),
        (
            "opensanctions",
            "screen",
            {"name": "T"},
            {"entity_type": "company", "url": "x"},
            "forward_params_invalid",
        ),
    ],
)
async def test_forward_rejects_unlisted(
    service: VaultService,
    engine: AsyncEngine,
    vendor: str,
    op: str,
    tokens: dict[str, str],
    params: dict[str, Any],
    code: str,
) -> None:
    token = await service.tokenize(TENANT, SUBJECT, "business_name", "Synthetic Co")
    with pytest.raises(VaultError) as exc:
        await service.forward("worker", TENANT, vendor, op, dict.fromkeys(tokens, token), params)
    assert (exc.value.status, exc.value.code) == (422, code)
    assert await audit_rows(engine) == []  # rejected before anything was decrypted


async def test_forward_caller_and_token_failures(
    service: VaultService, engine: AsyncEngine
) -> None:
    token = await service.tokenize(TENANT, SUBJECT, "business_name", "Synthetic Co")
    with pytest.raises(VaultError) as exc:
        await service.forward(
            "api", TENANT, "opensanctions", "screen", {"name": token}, {"entity_type": "company"}
        )
    assert exc.value.status == 403
    with pytest.raises(VaultError) as exc:
        await service.forward(
            "worker", OTHER, "opensanctions", "screen", {"name": token}, {"entity_type": "company"}
        )
    assert exc.value.status == 404
    assert [r.outcome for r in await audit_rows(engine)] == ["denied"]


class _TimeoutSanctions:
    name = "opensanctions"

    async def screen(self, subject: ScreeningSubject) -> Any:
        raise VendorTimeoutError("opensanctions", "match")


async def test_forward_vendor_error_is_502(engine: AsyncEngine) -> None:
    svc = VaultService(engine, LocalKek(KEK), sanctions=_TimeoutSanctions(), kyb=MockKyb())
    token = await svc.tokenize(TENANT, SUBJECT, "business_name", "Synthetic Co")
    with pytest.raises(VaultError) as exc:
        await svc.forward(
            "worker", TENANT, "opensanctions", "screen", {"name": token}, {"entity_type": "company"}
        )
    assert (exc.value.status, exc.value.code) == (502, "vendor_timeout")


async def test_forward_value_not_fitting_vendor_field(service: VaultService) -> None:
    tin = await service.tokenize(TENANT, SUBJECT, "tax_id", "not-a-tin")
    legal = await service.tokenize(TENANT, SUBJECT, "legal_name", "Synthetic LLC")
    with pytest.raises(VaultError) as exc:
        await service.forward(
            "worker",
            TENANT,
            "middesk",
            "verify",
            {"legal_name": legal, "tin": tin},
            {"external_id": "case_0190f5b2-7c1e-7a00-8000-000000000001"},
        )
    assert exc.value.code == "forward_value_invalid"


async def test_audit_chain_verifies_and_detects_tampering(
    service: VaultService, engine: AsyncEngine
) -> None:
    assert await service.verify_audit(TENANT)  # empty chain
    token = await service.tokenize(TENANT, SUBJECT, "email", EMAIL)
    for purpose in ("merchant_self_view", "marketing", "merchant_notification"):
        with contextlib.suppress(VaultError):
            await service.reveal("api", TENANT, token, purpose)
    rows = await audit_rows(engine)
    assert [r.seq for r in rows] == [1, 2, 3]
    assert rows[1].prev_hash == rows[0].hash
    assert await service.verify_audit(TENANT)
    async with engine.begin() as conn:
        await conn.execute(
            update(db.reveal_audit).where(db.reveal_audit.c.seq == 2).values(outcome="allowed")
        )
    assert not await service.verify_audit(TENANT)


async def test_audit_head_mismatch_detected(service: VaultService, engine: AsyncEngine) -> None:
    token = await service.tokenize(TENANT, SUBJECT, "email", EMAIL)
    await service.reveal("api", TENANT, token, "merchant_self_view")
    async with engine.begin() as conn:
        await conn.execute(update(db.reveal_audit_heads).values(seq=5))
    assert not await service.verify_audit(TENANT)
    async with engine.begin() as conn:
        await conn.execute(update(db.reveal_audit_heads).values(seq=1))
        await conn.execute(update(db.reveal_audit).values(prev_hash=b"\x01" * 32))
    assert not await service.verify_audit(TENANT)


async def test_forward_refuses_field_mismatch(service: VaultService, engine: AsyncEngine) -> None:
    """A token stored as one kind of value can't be sent to a vendor as another."""
    tin = await service.tokenize(TENANT, SUBJECT, "tax_id", "000000001")
    with pytest.raises(VaultError) as exc:
        await service.forward(
            "worker", TENANT, "opensanctions", "screen", {"name": tin}, {"entity_type": "company"}
        )
    assert (exc.value.status, exc.value.code) == (422, "forward_tokens_invalid")
    [row] = await audit_rows(engine)
    assert (row.operation, row.outcome, row.field) == ("forward", "denied", "tax_id")


async def test_forward_refuses_mixed_subjects(service: VaultService, engine: AsyncEngine) -> None:
    """One vendor call carries one merchant's values only."""
    legal = await service.tokenize(TENANT, SUBJECT, "legal_name", "Synthetic Candles LLC")
    other_tin = await service.tokenize(TENANT, SUBJECT_2, "tax_id", "000000002")
    with pytest.raises(VaultError) as exc:
        await service.forward(
            "worker",
            TENANT,
            "middesk",
            "verify",
            {"legal_name": legal, "tin": other_tin},
            {"external_id": "case_0190f5b2-7c1e-7a00-8000-000000000001"},
        )
    assert (exc.value.status, exc.value.code) == (422, "forward_tokens_invalid")
    assert "denied" in {r.outcome for r in await audit_rows(engine)}


async def test_shred_only_by_api(service: VaultService, engine: AsyncEngine) -> None:
    token = await service.tokenize(TENANT, SUBJECT, "email", EMAIL)
    with pytest.raises(VaultError) as exc:
        await service.shred_subject("worker", TENANT, SUBJECT)
    assert (exc.value.status, exc.value.code) == (403, "caller_not_allowed")
    assert await service.reveal("api", TENANT, token, "merchant_self_view") == EMAIL
    outcomes = {(r.operation, r.outcome, r.caller_service) for r in await audit_rows(engine)}
    assert ("shred_subject", "denied", "worker") in outcomes
