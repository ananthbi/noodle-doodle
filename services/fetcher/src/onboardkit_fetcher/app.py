"""Fetcher HTTP service (:8200, internal only; called by `worker`)."""

from __future__ import annotations

import time

import httpx
import structlog
from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from onboardkit_fetcher.auth import InternalAuthError, verify_internal_token
from onboardkit_fetcher.fetch import Fetcher, FetchRequest, FetchResult
from onboardkit_fetcher.netguard import Resolver, system_resolver
from onboardkit_fetcher.observability import (
    configure_logging,
    configure_tracing,
    fetch_bytes,
    fetch_counter,
    fetch_duration,
    tracer,
)
from onboardkit_fetcher.settings import FetcherSettings

log = structlog.get_logger("onboardkit_fetcher")
ALLOWED_CALLERS = frozenset({"worker"})
PROBLEM = "application/problem+json"


def _problem(status: int, code: str, title: str) -> JSONResponse:
    return JSONResponse(
        {
            "type": f"https://onboardkit.example/problems/{code}",
            "title": title,
            "status": status,
            "code": code,
        },
        status_code=status,
        media_type=PROBLEM,
    )


def create_app(
    settings: FetcherSettings | None = None,
    *,
    resolver: Resolver = system_resolver,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    cfg = settings or FetcherSettings()
    configure_logging()
    fetcher = Fetcher(cfg, resolver=resolver, transport=transport)
    app = FastAPI(title="OnboardKit fetcher", docs_url=None, redoc_url=None, openapi_url=None)
    configure_tracing(app, "onboardkit-fetcher")

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, __: RequestValidationError) -> JSONResponse:
        return _problem(422, "validation_failed", "Invalid request body")

    @app.exception_handler(InternalAuthError)
    async def _auth(_: Request, exc: InternalAuthError) -> JSONResponse:
        return _problem(exc.status, exc.code, "Internal authentication failed")

    @app.get("/healthz")
    async def healthz() -> dict[str, object]:
        return {"status": "ok", "offline": fetcher.offline}

    @app.post("/internal/v1/fetch", response_model=FetchResult)
    async def fetch(
        body: FetchRequest, authorization: str | None = Header(default=None)
    ) -> FetchResult:
        caller = verify_internal_token(
            authorization,
            secret=cfg.fetcher_internal_secret.get_secret_value(),
            audience="fetcher",
            allowed_callers=ALLOWED_CALLERS,
        )
        started = time.perf_counter()
        with tracer.start_as_current_span("fetcher.fetch") as span:
            result = await fetcher.fetch(body.url)
            outcome = "blocked" if result.blocked_reason else "ok"
            span.set_attribute("fetch.outcome", outcome)
            span.set_attribute("fetch.blocked_reason", result.blocked_reason or "")
            span.set_attribute("http.status_code", result.status or 0)
        duration_ms = (time.perf_counter() - started) * 1000
        attrs = {"outcome": outcome, "blocked_reason": result.blocked_reason or "none"}
        fetch_counter.add(1, attrs)
        fetch_duration.record(duration_ms, attrs)
        fetch_bytes.record(len(result.text.encode()), attrs)
        # URL and text are never logged: a social handle can identify a sole proprietor.
        log.info(
            "fetch.done",
            caller=caller,
            outcome=outcome,
            blocked_reason=result.blocked_reason,
            status=result.status,
            truncated=result.truncated,
            duration_ms=round(duration_ms, 1),
        )
        return result

    return app
