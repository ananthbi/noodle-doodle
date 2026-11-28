from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from onboardkit_api.app import create_app
from onboardkit_api.deps import Deps
from onboardkit_api.testing import idem, make_test_deps

Session = dict[str, Any]


@pytest.fixture
def deps() -> Deps:
    return make_test_deps()


@pytest.fixture
def app(deps: Deps) -> FastAPI:
    return create_app(deps)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as c:
        yield c


@pytest.fixture
def new_session(client: httpx.AsyncClient) -> Callable[[], Awaitable[Session]]:
    async def make() -> Session:
        resp = await client.post("/v1/sessions", headers=idem())
        assert resp.status_code == 201, resp.text
        body: Session = resp.json()
        return body

    return make


@pytest.fixture
def admin_token(deps: Deps) -> str:
    assert deps.dev_oidc is not None
    return deps.dev_oidc.mint("admin@example.test", ["platform_admin"])
