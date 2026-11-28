"""RFC 9457 problem responses: shape, codes, and no leakage of internals or inputs."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from onboardkit_api.app import create_app
from onboardkit_api.deps import Deps
from onboardkit_api.problems import PROBLEM_BASE, problem_body, pydantic_pointer
from onboardkit_api.ratelimit import InMemoryRateLimiter
from onboardkit_api.testing import MemoryStore, bearer, idem, make_test_deps

NewSession = Callable[[], Awaitable[dict[str, Any]]]
REQUIRED = {"type", "title", "status", "code"}


def assert_problem(resp: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    assert resp.headers["content-type"].startswith("application/problem+json")
    body: dict[str, Any] = resp.json()
    assert set(body) >= REQUIRED
    assert body["code"] == code
    assert body["status"] == status
    assert body["type"] == f"{PROBLEM_BASE}{code}"
    return body


def test_problem_body_and_pointer() -> None:
    body = problem_body("not_found", detail="x" * 5000)
    assert len(str(body["detail"])) == 1000
    assert pydantic_pointer(("body", "edits", "channels", 0)) == "/edits/channels/0"
    assert pydantic_pointer(("a/b~c",)) == "/a~1b~0c"


async def test_unknown_route_is_problem_404(client: httpx.AsyncClient) -> None:
    assert_problem(await client.get("/nope"), 404, "not_found")


async def test_method_not_allowed(client: httpx.AsyncClient) -> None:
    resp = await client.delete("/v1/sessions")
    assert_problem(resp, 405, "malformed_request")
    # RFC 9110: a 405 must carry Allow (found by the Schemathesis contract run, tests/contract).
    assert resp.headers.get("allow") == "POST"


async def test_unsupported_media_type(client: httpx.AsyncClient, new_session: NewSession) -> None:
    s = await new_session()
    resp = await client.post(
        f"/v1/cases/{s['case_id']}/messages",
        headers={**bearer(s["session_token"]), **idem(), "Content-Type": "text/plain"},
        content=b"hello",
    )
    assert_problem(resp, 415, "unsupported_media_type")


async def test_malformed_json(client: httpx.AsyncClient, new_session: NewSession) -> None:
    s = await new_session()
    resp = await client.post(
        f"/v1/cases/{s['case_id']}/messages",
        headers={**bearer(s["session_token"]), **idem(), "Content-Type": "application/json"},
        content=b"{not json",
    )
    assert_problem(resp, 400, "malformed_request")


async def test_payload_too_large(client: httpx.AsyncClient, new_session: NewSession) -> None:
    s = await new_session()
    resp = await client.post(
        f"/v1/cases/{s['case_id']}/messages",
        headers={**bearer(s["session_token"]), **idem(), "Content-Type": "application/json"},
        content=b'{"text": "' + b"a" * 70_000 + b'"}',
    )
    assert_problem(resp, 413, "payload_too_large")


async def test_validation_errors_do_not_echo_input(
    client: httpx.AsyncClient, new_session: NewSession
) -> None:
    s = await new_session()
    secret_text = "x" * 4001
    resp = await client.post(
        f"/v1/cases/{s['case_id']}/messages",
        headers={**bearer(s["session_token"]), **idem()},
        json={"text": secret_text, "tenant_id": "ten_default"},
    )
    body = assert_problem(resp, 422, "validation_failed")
    pointers = {e["pointer"] for e in body["errors"]}
    assert pointers == {"/text", "/tenant_id"}
    assert secret_text not in resp.text


async def test_unauthenticated_has_www_authenticate(client: httpx.AsyncClient) -> None:
    resp = await client.get("/v1/admin/tenants")
    assert_problem(resp, 401, "unauthenticated")
    assert resp.headers["www-authenticate"] == "Bearer"


async def test_internal_error_hides_details(deps: Deps) -> None:
    class Boom(MemoryStore):
        def tenant(self, tenant_id: str) -> Any:
            raise RuntimeError("SELECT secret FROM table -- connection string postgres://u:p@h")

    deps.store = Boom()
    app: FastAPI = create_app(deps)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as c:
        resp = await c.post("/v1/sessions", headers=idem())
    body = assert_problem(resp, 500, "internal_error")
    assert "SELECT" not in resp.text
    assert "postgres" not in resp.text
    assert set(body) <= REQUIRED | {"trace_id", "detail"}


async def test_rate_limited_returns_429_with_retry_after() -> None:
    deps = make_test_deps(rate_limiter=InMemoryRateLimiter(limit=2, clock=lambda: 1000.0))
    app = create_app(deps)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as c:
        statuses = [(await c.post("/v1/sessions", headers=idem())).status_code for _ in range(3)]
        limited = await c.post("/v1/sessions", headers=idem())
        health = await c.get("/healthz")
    assert statuses == [201, 201, 429]
    assert_problem(limited, 429, "rate_limited")
    assert int(limited.headers["retry-after"]) >= 1
    assert "ratelimit-policy" in limited.headers
    assert health.status_code == 200  # probes are exempt


@pytest.mark.parametrize("clock_values", [[0.0, 59.0, 61.0]])
async def test_rate_limiter_window_resets(clock_values: list[float]) -> None:
    times = iter(clock_values)
    limiter = InMemoryRateLimiter(limit=1, clock=lambda: next(times))
    assert (await limiter.hit("k")).allowed
    assert not (await limiter.hit("k")).allowed
    assert (await limiter.hit("k")).allowed


async def test_method_not_allowed_lists_every_route_method(client: httpx.AsyncClient) -> None:
    # GET and POST /v1/admin/tenants are separate routes; Allow must name both (Schemathesis ST205).
    resp = await client.request("OPTIONS", "/v1/admin/tenants")
    assert resp.status_code == 405
    assert resp.headers.get("allow") == "GET, POST"
