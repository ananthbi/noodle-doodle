from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr, ValidationError

from onboardkit_vault.audit import ZERO_HASH, RevealAuditEntry, canonical_json, rfc3339
from onboardkit_vault.crypto import (
    DecryptionError,
    KmsAdapter,
    LocalKek,
    new_key,
    open_sealed,
    seal,
    secret_aad,
    tenant_key_aad,
    unwrap_key,
    wrap_key,
)
from onboardkit_vault.settings import VaultSettings

KEY = bytes(range(32))


@given(value=st.binary(max_size=4096), aad=st.binary(max_size=200))
def test_seal_roundtrip(value: bytes, aad: bytes) -> None:
    nonce, ct = seal(KEY, value, aad)
    assert len(nonce) == 12
    assert open_sealed(KEY, nonce, ct, aad) == value


def test_aad_binds_context() -> None:
    aad = secret_aad("tok_a", "ten_default", "mrc_1", "email")
    nonce, ct = seal(KEY, b"synthetic@example.com", aad)
    for wrong in (
        secret_aad("tok_b", "ten_default", "mrc_1", "email"),  # swapped between rows
        secret_aad("tok_a", "ten_other", "mrc_1", "email"),  # moved to another tenant
        secret_aad("tok_a", "ten_default", "mrc_1", "tax_id"),  # relabelled field
    ):
        with pytest.raises(DecryptionError):
            open_sealed(KEY, nonce, ct, wrong)
    with pytest.raises(DecryptionError):
        open_sealed(new_key(), nonce, ct, aad)
    with pytest.raises(DecryptionError):
        open_sealed(KEY, nonce, ct[:-1] + bytes([ct[-1] ^ 1]), aad)


async def test_key_wrapping_and_local_kek() -> None:
    kek = LocalKek(KEY)
    assert isinstance(kek, KmsAdapter)
    tenant_key = new_key()
    wrapped = await kek.wrap(tenant_key, tenant_key_aad("ten_default", 1))
    assert tenant_key not in wrapped
    assert await kek.unwrap(wrapped, tenant_key_aad("ten_default", 1)) == tenant_key
    with pytest.raises(DecryptionError):
        await kek.unwrap(wrapped, tenant_key_aad("ten_default", 2))
    with pytest.raises(DecryptionError):
        await LocalKek(new_key()).unwrap(wrapped, tenant_key_aad("ten_default", 1))
    with pytest.raises(DecryptionError):
        unwrap_key(KEY, b"short", b"")
    assert unwrap_key(KEY, wrap_key(KEY, b"k" * 32, b"x"), b"x") == b"k" * 32
    with pytest.raises(ValueError, match="32 bytes"):
        LocalKek(b"short")


def test_canonical_json_and_timestamps() -> None:
    assert canonical_json({"b": 1, "a": None, "c": "é"}) == '{"a":null,"b":1,"c":"é"}'.encode()
    with pytest.raises(TypeError):
        canonical_json({"a": 1.5})
    ts = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)
    assert rfc3339(ts) == "2026-11-27T10:00:00.000000Z"
    with pytest.raises(ValueError, match="timezone"):
        rfc3339(datetime(2026, 11, 27))  # noqa: DTZ001


def test_chain_hash_is_sha256_of_prev_and_jcs() -> None:
    entry = RevealAuditEntry(
        tenant_id="ten_default",
        seq=1,
        occurred_at=datetime(2026, 11, 27, 10, 0, tzinfo=UTC),
        operation="reveal",
        purpose="merchant_self_view",
        caller_service="api",
        outcome="denied",
        token="tok_x",
    )
    expected = hashlib.sha256(
        ZERO_HASH
        + b'{"caller_service":"api","field":null,"occurred_at":"2026-11-27T10:00:00.000000Z",'
        b'"operation":"reveal","outcome":"denied","purpose":"merchant_self_view","seq":1,'
        b'"subject_id":null,"tenant_id":"ten_default","token":"tok_x","vendor":null}'
    ).digest()
    assert entry.chain_hash(ZERO_HASH) == expected
    with pytest.raises(ValueError, match="32 bytes"):
        entry.chain_hash(b"short")


def _settings(**kw: object) -> VaultSettings:
    base: dict[str, object] = {
        "env": "test",
        "vault_database_url": "sqlite+aiosqlite:///:memory:",
        "vault_api_secret": SecretStr("a" * 32),
        "vault_worker_secret": SecretStr("w" * 32),
        "dev_kek_b64": SecretStr(base64.b64encode(bytes(32)).decode()),
    }
    base.update(kw)
    return VaultSettings(**base)  # type: ignore[arg-type]


def test_settings_guards() -> None:
    assert _settings().dev_kek() == bytes(32)
    real = SecretStr(base64.b64encode(KEY).decode())
    assert _settings(env="sandbox", dev_kek_b64=real).dev_kek() == KEY
    with pytest.raises(ValidationError, match="placeholder"):
        _settings(env="sandbox")
    with pytest.raises(ValidationError, match="prod"):
        _settings(env="prod", dev_kek_b64=real)
    with pytest.raises(ValidationError, match="required"):
        _settings(dev_kek_b64=None)
    with pytest.raises(ValidationError, match="32 bytes"):
        _settings(dev_kek_b64=SecretStr(base64.b64encode(b"short").decode()))
    with pytest.raises(ValidationError, match="base64"):
        _settings(dev_kek_b64=SecretStr("***"))
    with pytest.raises(ValidationError, match="VAULT_API_SECRET must be at least 32 characters"):
        _settings(vault_api_secret=SecretStr("short"))
    with pytest.raises(ValidationError, match="VAULT_WORKER_SECRET must be at least 32"):
        _settings(vault_worker_secret=SecretStr("short"))
    with pytest.raises(ValidationError, match="not allowed on Fly"):
        _settings(fly_app_name="onboardkit-sandbox-vault")
    with pytest.raises(ValidationError, match="must differ"):
        _settings(vault_worker_secret=SecretStr("a" * 32))
    dev_api = SecretStr("dev-vault-api-secret-change-me-000000000000")
    assert _settings(vault_api_secret=dev_api).caller_keys()["api"] == dev_api.get_secret_value()
    with pytest.raises(ValidationError, match="dev default"):
        _settings(env="sandbox", dev_kek_b64=real, vault_api_secret=dev_api)
