from __future__ import annotations

import json
from pathlib import Path

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

from onboardkit_core.constants import ONBOARDING_QUEUE, ONBOARDING_WORKFLOW
from onboardkit_worker.adapters.bundles import FileBundleSource
from onboardkit_worker.adapters.internal_http import FetcherClient, VaultClient
from onboardkit_worker.health import create_health_app
from onboardkit_worker.ports import Mutation
from onboardkit_worker.signals import KycUpdated, MerchantConfirmed, PaymentCompleted, parse

SECRET = "test-internal-secret-0123456789abcdef0123"
REPO = Path(__file__).resolve().parents[3]


def _transport(seen: list[httpx.Request], body: dict[str, object]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler)


async def test_fetcher_client_sends_internal_token() -> None:
    seen: list[httpx.Request] = []
    body = {
        "requested_url": "a.example",
        "final_url": "https://a.example/",
        "status": 200,
        "text": "hi",
        "content_sha256": "0" * 64,
        "truncated": False,
        "blocked_reason": None,
    }
    client = FetcherClient("http://fetcher:8200", SECRET, transport=_transport(seen, body))
    res = await client.fetch("a.example")
    await client.aclose()
    assert (res.status, res.text, res.blocked_reason) == (200, "hi", None)
    [req] = seen
    assert req.url.path == "/internal/v1/fetch"
    # Bare handles get https:// (the fetcher refuses scheme-less URLs with scheme_not_allowed).
    assert json.loads(req.content) == {"url": "https://a.example"}
    token = req.headers["Authorization"].removeprefix("Bearer ")
    claims = jwt.decode(token, SECRET, algorithms=["HS256"], audience="fetcher")
    assert claims["sub"] == "worker"
    assert claims["exp"] - claims["iat"] <= 60


async def test_vault_client_tokenize_and_forward() -> None:
    seen: list[httpx.Request] = []
    client = VaultClient(
        "http://vault:8100", SECRET, transport=_transport(seen, {"token": "tok_x"})
    )
    assert await client.tokenize("ten_default", "mrc_1", "business_name", "Acme") == "tok_x"
    req = seen[0]
    assert req.url.path == "/internal/v1/tokens"
    assert json.loads(req.content)["field"] == "business_name"
    assert jwt.decode(
        req.headers["Authorization"][7:], SECRET, algorithms=["HS256"], audience="vault"
    )

    seen.clear()
    fwd = VaultClient(
        "http://vault:8100",
        SECRET,
        transport=_transport(seen, {"vendor_response": {"status": "pass"}}),
    )
    resp = await fwd.forward(
        "ten_default", "opensanctions", "screen", {"name": "tok_x"}, {"country": "US"}
    )
    assert resp == {"status": "pass"}
    assert json.loads(seen[0].content)["tokens"] == {"name": "tok_x"}
    await client.aclose()
    await fwd.aclose()


async def test_vault_forward_rejects_bad_shape() -> None:
    client = VaultClient("http://vault:8100", SECRET, transport=_transport([], {"oops": 1}))
    with pytest.raises(ValueError, match="vendor_response"):
        await client.forward("ten_default", "opensanctions", "screen", {}, {})
    await client.aclose()


def test_health_endpoint() -> None:
    client = TestClient(create_health_app())
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_bundle_source_caches_and_resolves_by_hash() -> None:
    src = FileBundleSource(REPO / "packs", REPO / "tenants")
    b1 = src.current("ten_default")
    assert src.current("ten_default") is b1
    assert src.by_hash("ten_default", b1.hash) is b1
    assert src.by_hash("ten_default", "e" * 64) is None


@pytest.mark.parametrize(
    ("model", "raw", "ok"),
    [
        (MerchantConfirmed, {"profile_revision": 1}, True),
        (MerchantConfirmed, {"profile_revision": 0}, False),
        (MerchantConfirmed, None, False),
        (PaymentCompleted, {"provider": "mock", "order_id": "ORD1", "vendor_event_id": "e"}, True),
        (
            PaymentCompleted,
            {"provider": "mock", "order_id": "bad id!", "vendor_event_id": "e"},
            False,
        ),
    ],
)
def test_signal_parsing(model: type, raw: object, ok: bool) -> None:
    assert (parse(model, raw) is not None) is ok


def test_kyc_terminal_detection() -> None:
    base = {"provider": "persona", "inquiry_id": "inq_1", "vendor_event_id": "e"}
    assert KycUpdated(**base, event_name="inquiry.completed").is_terminal
    assert KycUpdated(**base, event_name="inquiry.started", status="completed").is_terminal
    assert not KycUpdated(**base, event_name="inquiry.started", status="pending").is_terminal


def test_mutation_rejects_unknown_case_columns() -> None:
    with pytest.raises(ValueError, match="not updatable"):
        Mutation("ten_default", "case_x", case_updates={"tenant_id": "ten_other"})


def test_dbos_registration_uses_shared_names() -> None:
    from onboardkit_worker import app

    assert ONBOARDING_QUEUE == "onboarding"
    assert app.WORKER_CONCURRENCY > 0
    assert app.onboarding_workflow.__qualname__ == "onboarding_workflow"
    assert ONBOARDING_WORKFLOW == "onboarding_workflow"
    url = app.system_database_url("postgresql+asyncpg://u@db:5432/onboardkit")
    # Must match the api's DBOS client (Settings.effective_dbos_system_database_url).
    assert url == "postgresql://u@db:5432/onboardkit_dbos_sys"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("instagram.com/mayaslowburn", "https://instagram.com/mayaslowburn"),
        (" //rosastacos.com ", "https://rosastacos.com"),
        ("http://a.example/x", "http://a.example/x"),
        ("https://a.example", "https://a.example"),
        ("ftp://a.example", "ftp://a.example"),  # left alone; the fetcher blocks it
    ],
)
def test_with_scheme(raw: str, expected: str) -> None:
    from onboardkit_worker.adapters.internal_http import with_scheme

    assert with_scheme(raw) == expected


def test_system_clock_and_ids() -> None:
    from datetime import UTC

    from onboardkit_worker.adapters.system import CoreIds, UtcClock

    assert UtcClock().now().tzinfo is UTC
    assert CoreIds().new("dec").startswith("dec_")
