from __future__ import annotations

import base64
import time
from collections.abc import AsyncIterator, Callable

import jwt
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from onboardkit_providers.mocks import MockKyb, MockSanctions
from onboardkit_vault.crypto import LocalKek
from onboardkit_vault.db import make_engine, metadata
from onboardkit_vault.service import VaultService
from onboardkit_vault.settings import VaultSettings

API_SECRET = "unit-test-vault-api-secret-0123456789abcdef"
WORKER_SECRET = "unit-test-vault-worker-secret-0123456789abcd"
CALLER_KEYS = {"api": API_SECRET, "worker": WORKER_SECRET}
KEK = bytes(range(32))
TENANT = "ten_default"
OTHER_TENANT = "ten_0190f5b2-7c1e-7a00-8000-0000000000aa"
SUBJECT = "mrc_0190f5b2-7c1e-7a00-8000-000000000001"
SUBJECT_2 = "mrc_0190f5b2-7c1e-7a00-8000-000000000002"


def vault_settings(**kw: object) -> VaultSettings:
    base: dict[str, object] = {
        "env": "test",
        "vault_database_url": "sqlite+aiosqlite:///:memory:",
        "vault_api_secret": SecretStr(API_SECRET),
        "vault_worker_secret": SecretStr(WORKER_SECRET),
        "dev_kek_b64": SecretStr(base64.b64encode(KEK).decode()),
    }
    base.update(kw)
    return VaultSettings(**base)  # type: ignore[arg-type]


@pytest.fixture
def caller_keys() -> dict[str, str]:
    return dict(CALLER_KEYS)


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    eng = make_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as conn:
        await conn.run_sync(metadata.create_all)
    yield eng
    await eng.dispose()


@pytest.fixture
def service(engine: AsyncEngine) -> VaultService:
    return VaultService(engine, LocalKek(KEK), sanctions=MockSanctions(), kyb=MockKyb())


@pytest.fixture
def internal_token() -> Callable[..., str]:
    def _mint(
        sub: str = "worker", aud: str = "vault", ttl: int = 60, signer: str | None = None
    ) -> str:
        """Sign with the caller's own key; `signer` names another caller's key (to forge)."""
        now = int(time.time())
        claims = {"sub": sub, "aud": aud, "iat": now, "exp": now + ttl}
        key = CALLER_KEYS.get(signer or sub, API_SECRET)
        return jwt.encode(claims, key, algorithm="HS256")

    return _mint
