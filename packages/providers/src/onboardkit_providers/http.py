"""Resilient vendor HTTP client: timeouts, jittered retries, idempotency keys, circuit breaker.

Never logs request/response bodies or query strings (they can contain PII). Log fields are an
allowlist: vendor, operation, status, attempt, duration_ms, outcome.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx
import structlog
from opentelemetry.propagate import inject

from onboardkit_providers.errors import (
    CircuitOpenError,
    VendorRejectedError,
    VendorResponseInvalidError,
    VendorTimeoutError,
    VendorUnavailableError,
)
from onboardkit_providers.resilience import CircuitBreaker, RetryPolicy
from onboardkit_providers.telemetry import tracer, vendor_duration, vendor_requests

log = structlog.get_logger("onboardkit_providers.http")

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
DEFAULT_TIMEOUT = httpx.Timeout(5.0, connect=2.0)

Sleep = Callable[[float], Awaitable[None]]
HeaderHook = Callable[[], Awaitable[Mapping[str, str]]]


class VendorHttpClient:
    def __init__(
        self,
        vendor: str,
        base_url: str,
        *,
        headers: Mapping[str, str] | None = None,
        auth_headers: HeaderHook | None = None,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        retry: RetryPolicy | None = None,
        breaker: CircuitBreaker | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.vendor = vendor
        self.retry = retry or RetryPolicy()
        self.breaker = breaker or CircuitBreaker()
        self._auth_headers = auth_headers
        self._sleep = sleep
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"User-Agent": "OnboardKit/0.1", **(headers or {})},
            timeout=timeout,
            transport=transport,
            trust_env=False,
            follow_redirects=False,
        )

    def set_auth_headers(self, hook: HeaderHook) -> None:
        """Late-bind the auth hook (PayPal's OAuth token comes from the owning adapter)."""
        self._auth_headers = hook

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(
        self,
        operation: str,
        method: str,
        path: str,
        *,
        json: Any = None,
        data: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        idempotency_key: str | None = None,
        idempotency_header: str = "Idempotency-Key",
        use_auth: bool = True,
    ) -> httpx.Response:
        if not self.breaker.allow():
            vendor_requests.add(
                1, {"vendor": self.vendor, "operation": operation, "outcome": "open"}
            )
            raise CircuitOpenError(self.vendor, operation)

        with tracer.start_as_current_span(
            f"vendor.{self.vendor}.{operation}",
            attributes={"vendor": self.vendor, "operation": operation, "http.method": method},
        ) as span:
            last_timeout = False
            for attempt in range(1, self.retry.max_attempts + 1):
                hdrs: dict[str, str] = dict(headers or {})
                if use_auth and self._auth_headers is not None:
                    hdrs.update(await self._auth_headers())
                if idempotency_key is not None:
                    hdrs[idempotency_header] = idempotency_key
                inject(hdrs)
                started = time.perf_counter()
                retry_delay: float | None = None
                try:
                    resp = await self._client.request(
                        method, path, json=json, data=data, params=params, headers=hdrs
                    )
                except httpx.TimeoutException:
                    last_timeout = True
                    self._observe(operation, attempt, started, None, "timeout")
                except httpx.TransportError:
                    last_timeout = False
                    self._observe(operation, attempt, started, None, "transport_error")
                else:
                    last_timeout = False
                    if resp.status_code in RETRYABLE_STATUS:
                        self._observe(operation, attempt, started, resp.status_code, "retryable")
                        retry_delay = self.retry.retry_after(resp.headers.get("Retry-After"))
                    elif resp.status_code >= 400:
                        self._observe(operation, attempt, started, resp.status_code, "rejected")
                        # A 4xx is our request's fault, not the vendor's health.
                        self.breaker.record_success()
                        span.set_attribute("http.status_code", resp.status_code)
                        raise VendorRejectedError(
                            self.vendor, operation, f"http {resp.status_code}"
                        )
                    else:
                        self._observe(operation, attempt, started, resp.status_code, "ok")
                        self.breaker.record_success()
                        span.set_attribute("http.status_code", resp.status_code)
                        span.set_attribute("attempts", attempt)
                        return resp
                if attempt < self.retry.max_attempts:
                    await self._sleep(
                        retry_delay if retry_delay is not None else self.retry.backoff(attempt)
                    )

            self.breaker.record_failure()
            span.set_attribute("attempts", self.retry.max_attempts)
            if last_timeout:
                raise VendorTimeoutError(self.vendor, operation)
            raise VendorUnavailableError(self.vendor, operation)

    def _observe(
        self, operation: str, attempt: int, started: float, status: int | None, outcome: str
    ) -> None:
        duration_ms = (time.perf_counter() - started) * 1000
        attrs = {"vendor": self.vendor, "operation": operation, "outcome": outcome}
        vendor_requests.add(1, attrs)
        vendor_duration.record(duration_ms, attrs)
        log.info(
            "vendor.request",
            vendor=self.vendor,
            operation=operation,
            status=status,
            attempt=attempt,
            outcome=outcome,
            duration_ms=round(duration_ms, 1),
        )


def json_object(resp: httpx.Response, vendor: str, operation: str) -> dict[str, Any]:
    """Parse a JSON object body or raise `VendorResponseInvalidError` (without echoing the body)."""
    try:
        body = resp.json()
    except ValueError as exc:
        raise VendorResponseInvalidError(vendor, operation, "non-json body") from exc
    if not isinstance(body, dict):
        raise VendorResponseInvalidError(vendor, operation, "body is not an object")
    return body
