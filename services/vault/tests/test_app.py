"""Vault HTTP surface: auth matrix, status codes, no-store, no value echo, structured logs."""

from __future__ import annotations

import base64
import time
from collections.abc import AsyncIterator, Callable

import httpx
import jwt
import pytest
from pydantic import SecretStr
from structlog.testing import capture_logs

from onboardkit_providers import ProviderSettings, build_providers
from onboardkit_vault.app import create_app
from onboardkit_vault.auth import InternalAuthError, verify_internal_token
from onboardkit_vault.service import VaultService
from onboardkit_vault.settings import VaultSettings

TENANT = "ten_default"
SUBJECT = "mrc_0190f5b2-7c1e-7a00-8000-000000000001"
EMAIL = "maya.synthetic@example.com"


@pytest.fixture
async def client(
    service: VaultService, caller_keys: dict[str, str]
) -> AsyncIterator[httpx.AsyncClient]:
    settings = VaultSettings(
        env="test",
        vault_database_url="sqlite+aiosqlite:///:memory:",
        vault_api_secret=SecretStr(caller_keys["api"]),
        vault_worker_secret=SecretStr(caller_keys["worker"]),
        dev_kek_b64=SecretStr(base64.b64encode(bytes(range(32))).decode()),
    )
    app = create_app(
        settings, service=service, providers=build_providers(ProviderSettings(env="test"))
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://vault"
    ) as c:
        yield c


def bearer(mint: Callable[..., str], **kw: object) -> dict[str, str]:
    return {"Authorization": f"Bearer {mint(**kw)}"}


async def _tokenize(client: httpx.AsyncClient, mint: Callable[..., str]) -> str:
    resp = await client.post(
        "/internal/v1/tokens",
        json={"tenant_id": TENANT, "subject_id": SUBJECT, "field": "email", "value": EMAIL},
        headers=bearer(mint, sub="api"),
    )
    assert resp.status_code == 201
    token: str = resp.json()["token"]
    return token


async def test_happy_path_over_http(
    client: httpx.AsyncClient, internal_token: Callable[..., str]
) -> None:
    with capture_logs() as logs:
        token = await _tokenize(client, internal_token)
        reveal = await client.post(
            "/internal/v1/reveal",
            json={"tenant_id": TENANT, "token": token, "purpose": "merchant_notification"},
            headers=bearer(internal_token, sub="api"),
        )
        name = await client.post(
            "/internal/v1/tokens",
            json={
                "tenant_id": TENANT,
                "subject_id": SUBJECT,
                "field": "business_name",
                "value": "Volkov Trading",
            },
            headers=bearer(internal_token),
        )
        fwd = await client.post(
            "/internal/v1/forward",
            json={
                "tenant_id": TENANT,
                "vendor": "opensanctions",
                "operation": "screen",
                "tokens": {"name": name.json()["token"]},
                "params": {"entity_type": "company", "country": "US"},
            },
            headers=bearer(internal_token),
        )
        shred = await client.delete(
            f"/internal/v1/subjects/{TENANT}/{SUBJECT}", headers=bearer(internal_token, sub="api")
        )
        gone = await client.post(
            "/internal/v1/reveal",
            json={"tenant_id": TENANT, "token": token, "purpose": "merchant_notification"},
            headers=bearer(internal_token, sub="api"),
        )
    assert reveal.status_code == 200
    assert reveal.json() == {"value": EMAIL}
    assert reveal.headers["cache-control"] == "no-store"
    assert fwd.status_code == 200
    assert fwd.json()["vendor_response"]["match_score"] == 0.97
    assert "Volkov" not in fwd.text
    assert shred.status_code == 204
    assert gone.status_code == 410
    assert gone.headers["content-type"] == "application/problem+json"
    assert gone.json()["code"] == "subject_shredded"
    text = repr(logs)
    assert EMAIL not in text
    assert "Volkov" not in text
    assert token not in text
    assert {entry["operation"] for entry in logs} == {
        "tokenize",
        "reveal",
        "forward",
        "shred_subject",
    }


@pytest.mark.parametrize(
    ("kw", "status", "code"),
    [
        ({"aud": "fetcher"}, 401, "invalid_token"),
        ({"ttl": -120}, 401, "invalid_token"),
        ({"ttl": 3600}, 401, "token_lifetime_too_long"),
        # No key belongs to "web": whichever key signed it, `sub` does not match its caller.
        ({"sub": "web"}, 403, "caller_key_mismatch"),
        # T-V1: a peer signing with its own key cannot claim to be the other caller.
        ({"sub": "api", "signer": "worker"}, 403, "caller_key_mismatch"),
        ({"sub": "worker", "signer": "api"}, 403, "caller_key_mismatch"),
    ],
)
async def test_auth_matrix(
    client: httpx.AsyncClient,
    internal_token: Callable[..., str],
    kw: dict[str, object],
    status: int,
    code: str,
) -> None:
    body = {"tenant_id": TENANT, "subject_id": SUBJECT, "field": "email", "value": EMAIL}
    resp = await client.post("/internal/v1/tokens", json=body, headers=bearer(internal_token, **kw))
    assert (resp.status_code, resp.json()["code"]) == (status, code)
    anon = await client.post("/internal/v1/tokens", json=body)
    assert anon.status_code == 401
    forged = jwt.encode(
        {"sub": "api", "aud": "vault", "iat": int(time.time()), "exp": int(time.time()) + 60},
        "y" * 40,
        algorithm="HS256",
    )
    bad = await client.post(
        "/internal/v1/tokens", json=body, headers={"Authorization": f"Bearer {forged}"}
    )
    assert bad.status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        {"tenant_id": "ten_evil", "subject_id": SUBJECT, "field": "email", "value": EMAIL},
        {"tenant_id": TENANT, "subject_id": "mrc_1", "field": "email", "value": EMAIL},
        {"tenant_id": TENANT, "subject_id": SUBJECT, "field": "Email!", "value": EMAIL},
        {"tenant_id": TENANT, "subject_id": SUBJECT, "field": "email", "value": ""},
        {"tenant_id": TENANT, "subject_id": SUBJECT, "field": "email", "value": EMAIL, "x": 1},
    ],
)
async def test_validation_never_echoes_values(
    client: httpx.AsyncClient, internal_token: Callable[..., str], body: dict[str, object]
) -> None:
    resp = await client.post("/internal/v1/tokens", json=body, headers=bearer(internal_token))
    assert resp.status_code == 422
    assert resp.json()["code"] == "validation_failed"
    assert EMAIL not in resp.text


async def test_reveal_forward_refusals(
    client: httpx.AsyncClient, internal_token: Callable[..., str]
) -> None:
    token = await _tokenize(client, internal_token)
    denied = await client.post(
        "/internal/v1/reveal",
        json={"tenant_id": TENANT, "token": token, "purpose": "vendor_submission"},
        headers=bearer(internal_token, sub="api"),
    )
    assert (denied.status_code, denied.json()["code"]) == (403, "purpose_not_allowed")
    fwd = await client.post(
        "/internal/v1/forward",
        json={
            "tenant_id": TENANT,
            "vendor": "opensanctions",
            "operation": "screen",
            "tokens": {"name": token},
            "params": {"entity_type": "company"},
        },
        headers=bearer(internal_token, sub="api"),
    )
    assert fwd.status_code == 403
    worker_shred = await client.delete(
        f"/internal/v1/subjects/{TENANT}/{SUBJECT}", headers=bearer(internal_token, sub="worker")
    )
    assert (worker_shred.status_code, worker_shred.json()["code"]) == (403, "caller_not_allowed")
    missing = await client.delete(
        f"/internal/v1/subjects/{TENANT}/mrc_0190f5b2-7c1e-7a00-8000-0000000000ff",
        headers=bearer(internal_token, sub="api"),
    )
    assert missing.status_code == 404
    bad_path = await client.delete(
        f"/internal/v1/subjects/{TENANT}/not-a-subject", headers=bearer(internal_token)
    )
    assert bad_path.status_code == 422


async def test_health_and_readiness(client: httpx.AsyncClient) -> None:
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    assert (await client.get("/readyz")).json() == {"status": "ready"}


async def test_readiness_reports_db_failure(caller_keys: dict[str, str]) -> None:
    settings = VaultSettings(
        env="test",
        vault_database_url="sqlite+aiosqlite:////nonexistent-dir/vault.db",
        vault_api_secret=SecretStr(caller_keys["api"]),
        vault_worker_secret=SecretStr(caller_keys["worker"]),
        dev_kek_b64=SecretStr(base64.b64encode(bytes(range(32))).decode()),
    )
    app = create_app(settings, providers=build_providers(ProviderSettings(env="test")))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://v") as c:
        resp = await c.get("/readyz")
    assert (resp.status_code, resp.json()["code"]) == (503, "dependency_unavailable")


async def test_token_signed_with_fetcher_key_is_rejected(
    client: httpx.AsyncClient, caller_keys: dict[str, str]
) -> None:
    """A compromised fetcher holds only FETCHER_INTERNAL_SECRET; it must not be able to pose as
    the worker (or anyone) at the vault, even with perfectly formed `sub=worker, aud=vault`."""
    fetcher_key = "unit-test-fetcher-only-secret-0123456789ab"
    assert fetcher_key not in caller_keys.values()
    now = int(time.time())
    forged = jwt.encode(
        {"sub": "worker", "aud": "vault", "iat": now, "exp": now + 60}, fetcher_key, "HS256"
    )
    resp = await client.post(
        "/internal/v1/tokens",
        json={"tenant_id": TENANT, "subject_id": SUBJECT, "field": "email", "value": EMAIL},
        headers={"Authorization": f"Bearer {forged}"},
    )
    assert (resp.status_code, resp.json()["code"]) == (401, "invalid_token")
    shred = await client.delete(
        f"/internal/v1/subjects/{TENANT}/{SUBJECT}",
        headers={"Authorization": f"Bearer {forged}"},
    )
    assert shred.status_code == 401


def test_verify_internal_token_caller_must_be_allowed() -> None:
    """Key/sub agreement is necessary, not sufficient: the caller must also be allowed."""
    keys = {"api": "a" * 32, "worker": "w" * 32}
    now = int(time.time())
    token = jwt.encode({"sub": "api", "aud": "vault", "iat": now, "exp": now + 60}, "a" * 32)
    header = f"Bearer {token}"
    assert (
        verify_internal_token(
            header, keys=keys, audience="vault", allowed_callers=frozenset({"api"})
        )
        == "api"
    )
    with pytest.raises(InternalAuthError) as err:
        verify_internal_token(
            header, keys=keys, audience="vault", allowed_callers=frozenset({"worker"})
        )
    assert (err.value.code, err.value.status) == ("caller_not_allowed", 403)
