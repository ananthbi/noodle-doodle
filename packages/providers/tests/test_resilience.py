from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
import respx
from structlog.testing import capture_logs

from onboardkit_providers.errors import (
    CircuitOpenError,
    VendorRejectedError,
    VendorTimeoutError,
    VendorUnavailableError,
)
from onboardkit_providers.http import VendorHttpClient
from onboardkit_providers.resilience import CircuitBreaker, RetryPolicy

BASE = "https://vendor.test"


def test_backoff_full_jitter_bounds() -> None:
    p = RetryPolicy(base_delay_s=0.2, max_delay_s=1.0)
    assert p.backoff(1, rng=lambda: 1.0) == pytest.approx(0.2)
    assert p.backoff(3, rng=lambda: 1.0) == pytest.approx(0.8)
    assert p.backoff(10, rng=lambda: 1.0) == pytest.approx(1.0)
    assert p.backoff(4, rng=lambda: 0.0) == 0.0


@pytest.mark.parametrize(
    ("header", "expected"),
    [(None, None), ("2", 2.0), ("999", 5.0), ("-1", None), ("Wed, 21 Oct 2015 07:28:00 GMT", None)],
)
def test_retry_after(header: str | None, expected: float | None) -> None:
    assert RetryPolicy().retry_after(header) == expected


def _state(b: CircuitBreaker) -> str:
    return b.state


def test_breaker_open_half_open_close() -> None:
    now = [0.0]
    b = CircuitBreaker(failure_threshold=2, reset_after_s=10, clock=lambda: now[0])
    b.record_failure()
    assert _state(b) == "closed"
    assert b.allow()
    b.record_failure()
    assert _state(b) == "open"
    assert not b.allow()
    now[0] = 10.0
    assert _state(b) == "half_open"
    assert b.allow()  # one trial
    assert not b.allow()  # only one
    b.record_failure()  # trial failed: re-open
    assert _state(b) == "open"
    now[0] = 20.0
    assert b.allow()
    b.record_success()
    assert _state(b) == "closed"
    assert b.allow()


@respx.mock
async def test_retries_5xx_with_same_idempotency_key(
    make_client: Callable[..., VendorHttpClient],
) -> None:
    route = respx.post(f"{BASE}/x").mock(
        side_effect=[httpx.Response(503), httpx.Response(429), httpx.Response(201, json={})]
    )
    client = make_client("v", BASE)
    resp = await client.request("op", "POST", "/x", json={}, idempotency_key="k-1")
    assert resp.status_code == 201
    keys = {c.request.headers["Idempotency-Key"] for c in route.calls}
    assert route.call_count == 3
    assert keys == {"k-1"}


@respx.mock
async def test_honours_retry_after() -> None:
    slept: list[float] = []

    async def sleep(s: float) -> None:
        slept.append(s)

    respx.get(f"{BASE}/x").mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "1"}), httpx.Response(200)]
    )
    client = VendorHttpClient("v", BASE, sleep=sleep)
    await client.request("op", "GET", "/x")
    assert slept == [1.0]


@respx.mock
async def test_4xx_is_not_retried(make_client: Callable[..., VendorHttpClient]) -> None:
    route = respx.post(f"{BASE}/x").mock(return_value=httpx.Response(422))
    with pytest.raises(VendorRejectedError):
        await make_client("v", BASE).request("op", "POST", "/x")
    assert route.call_count == 1


@respx.mock
async def test_timeouts_exhaust_to_vendor_timeout(
    make_client: Callable[..., VendorHttpClient],
) -> None:
    route = respx.get(f"{BASE}/x").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(VendorTimeoutError) as exc:
        await make_client("v", BASE).request("op", "GET", "/x")
    assert route.call_count == 3
    assert exc.value.code == "vendor_timeout"


@respx.mock
async def test_transport_errors_exhaust_to_unavailable(
    make_client: Callable[..., VendorHttpClient],
) -> None:
    respx.get(f"{BASE}/x").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(VendorUnavailableError):
        await make_client("v", BASE).request("op", "GET", "/x")


@respx.mock
async def test_circuit_opens_and_short_circuits(
    make_client: Callable[..., VendorHttpClient],
) -> None:
    route = respx.get(f"{BASE}/x").mock(return_value=httpx.Response(500))
    client = make_client("v", BASE, breaker=CircuitBreaker(failure_threshold=2))
    for _ in range(2):
        with pytest.raises(VendorUnavailableError):
            await client.request("op", "GET", "/x")
    calls = route.call_count
    with pytest.raises(CircuitOpenError):
        await client.request("op", "GET", "/x")
    assert route.call_count == calls  # no network call while open


@respx.mock
async def test_logs_never_contain_bodies_or_auth(
    make_client: Callable[..., VendorHttpClient],
) -> None:
    respx.post(f"{BASE}/x").mock(
        return_value=httpx.Response(200, json={"name": "Synthetic Person"})
    )

    async def auth() -> dict[str, str]:
        return {"Authorization": "Bearer secret-token-value"}

    client = make_client("v", BASE, auth_headers=auth)
    with capture_logs() as logs:
        await client.request("op", "POST", "/x", json={"name": "Synthetic Person"})
    text = repr(logs)
    assert logs
    assert "Synthetic Person" not in text
    assert "secret-token-value" not in text
    assert set(logs[0]) <= {
        "event",
        "log_level",
        "vendor",
        "operation",
        "status",
        "attempt",
        "outcome",
        "duration_ms",
    }
