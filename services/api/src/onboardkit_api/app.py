"""FastAPI application factory for the public API (packages/contracts/openapi.yaml)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.routing import Match

from onboardkit_api.authz import ROUTE_POLICIES, staff_tenant_resolver
from onboardkit_api.deps import Deps
from onboardkit_api.eventbus import RedisEventBus
from onboardkit_api.middleware import AuthzMiddleware
from onboardkit_api.problems import FieldError as ProblemFieldError
from onboardkit_api.problems import ProblemError, from_error, problem_response, pydantic_pointer
from onboardkit_api.ratelimit import RedisRateLimiter
from onboardkit_api.routes import (
    admin,
    appeals,
    cases,
    events,
    health,
    review,
    sessions,
    webhooks,
)
from onboardkit_api.store_sql import SqlStore
from onboardkit_api.vault_client import HttpVaultClient
from onboardkit_api.webhooks import build_webhook_sources
from onboardkit_api.workflows import DbosWorkflowGateway
from onboardkit_core.auth import DevOidc, OidcVerifier
from onboardkit_core.db import create_engine, create_sessionmaker
from onboardkit_core.log import configure_logging, get_logger
from onboardkit_core.settings import Settings, get_settings
from onboardkit_core.telemetry import setup_telemetry

log = get_logger("onboardkit_api")


def build_deps(settings: Settings) -> Deps:
    """Production wiring. Nothing here connects eagerly; failures surface on /readyz and per
    request."""
    from redis.asyncio import Redis

    app_engine = create_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        statement_timeout_ms=settings.db_statement_timeout_ms,
    )
    platform_engine = (
        app_engine
        if settings.platform_database_url is None
        else create_engine(settings.effective_platform_database_url, pool_size=2)
    )
    redis = Redis.from_url(settings.redis_url, socket_timeout=2, socket_connect_timeout=2)
    vault = HttpVaultClient(settings.vault_url, settings.secret("vault_api_secret"))
    dev_oidc = DevOidc(settings.oidc_issuer, settings.oidc_audience) if settings.is_dev else None
    verify_staff = (
        dev_oidc.verify
        if dev_oidc is not None
        else OidcVerifier(settings.oidc_issuer, settings.oidc_audience, settings.jwks_url).verify
    )

    async def close() -> None:
        await vault.aclose()
        await redis.aclose()
        await app_engine.dispose()
        if platform_engine is not app_engine:
            await platform_engine.dispose()

    return Deps(
        settings=settings,
        store=SqlStore(create_sessionmaker(app_engine), create_sessionmaker(platform_engine)),
        workflows=DbosWorkflowGateway(settings.effective_dbos_system_database_url),
        bus=RedisEventBus(redis),
        vault=vault,
        webhook_sources=build_webhook_sources(),
        verify_staff=verify_staff,
        dev_oidc=dev_oidc,
        rate_limiter=RedisRateLimiter(redis, settings.rate_limit_per_minute, prefix="req"),
        session_rate_limiter=RedisRateLimiter(
            redis, settings.session_create_per_minute, prefix="session-create"
        ),
        webhook_rate_limiter=RedisRateLimiter(
            redis, settings.webhook_rate_limit_per_minute, prefix="webhook"
        ),
        staff_tenant=staff_tenant_resolver(
            settings.staff_org_tenants, allow_tid_claim=settings.is_dev
        ),
        on_shutdown=[close],
    )


def _allowed_methods(request: Request) -> str:
    """Methods of every route whose path matches the request (for a 405's Allow header)."""
    methods: set[str] = set()
    for route in request.app.routes:
        if isinstance(route, APIRoute):
            match, _ = route.matches(request.scope)
            if match is not Match.NONE:
                methods.update(route.methods or ())
    methods.discard("HEAD")
    return ", ".join(sorted(methods))


def _install_error_handlers(app: FastAPI) -> None:
    async def on_problem(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, ProblemError)  # noqa: S101 - registered for ProblemError only
        return from_error(exc)

    async def on_http(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, StarletteHTTPException)  # noqa: S101
        if exc.status_code == 404:
            return problem_response("not_found")
        if exc.status_code == 405:
            resp = problem_response("malformed_request", status=405)
            # RFC 9110 §15.5.6: a 405 MUST list every supported method. Starlette only reports the
            # first route whose path matched, so collect the methods of all routes for this path.
            allow = _allowed_methods(request) or (exc.headers or {}).get("Allow")
            if allow:
                resp.headers["Allow"] = allow
            return resp
        if exc.status_code >= 500:
            return problem_response("internal_error", status=exc.status_code)
        return problem_response("malformed_request", status=exc.status_code)

    async def on_validation(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, RequestValidationError)  # noqa: S101
        errors = [
            ProblemFieldError(pydantic_pointer(e.get("loc", ())), str(e.get("msg", "invalid")))
            for e in exc.errors()
        ]
        return problem_response("malformed_request", errors=errors)

    async def on_unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.error("http.unhandled_error", exc_type=type(exc).__name__)
        return problem_response("internal_error")

    app.add_exception_handler(ProblemError, on_problem)
    app.add_exception_handler(StarletteHTTPException, on_http)
    app.add_exception_handler(RequestValidationError, on_validation)
    app.add_exception_handler(Exception, on_unhandled)


def _mount_flat(app: FastAPI, router: APIRouter) -> None:
    """Register each route directly on the app router (not via include_router), so the authz
    middleware and the policy check see concrete `APIRoute`s with their path templates."""
    for route in router.routes:
        if not isinstance(route, APIRoute):  # pragma: no cover - modules only define API routes
            raise TypeError(f"unexpected route type {type(route).__name__}")
        app.router.add_api_route(
            route.path,
            route.endpoint,
            methods=sorted(route.methods or ()),
            status_code=route.status_code,
            include_in_schema=route.include_in_schema,
            name=route.name,
        )


def _assert_policies(app: FastAPI) -> None:
    """Deny by default: refuse to start if any route lacks an explicit access policy, or if a
    route is not a concrete APIRoute the middleware can match."""
    for route in app.routes:
        if not isinstance(route, APIRoute):
            raise RuntimeError(f"route {route!r} is not a concrete APIRoute")
        for method in (route.methods or set()) - {"HEAD", "OPTIONS"}:
            if (method, route.path) not in ROUTE_POLICIES:
                raise RuntimeError(f"route {method} {route.path} has no access policy")


def create_app(deps: Deps | None = None, settings: Settings | None = None) -> FastAPI:
    settings = deps.settings if deps is not None else (settings or get_settings())
    if deps is None:
        configure_logging("api", settings.env)
        setup_telemetry("api", settings.env, settings.otel_exporter_otlp_endpoint)
        deps = build_deps(settings)
    if deps.dev_oidc is not None and not settings.is_dev:
        raise RuntimeError("DevOidc is only allowed in ENV=local|test")
    resolved: Deps = deps

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        for close in resolved.on_shutdown:
            await close()

    app = FastAPI(
        title="OnboardKit API",
        version="0.1.0",
        lifespan=lifespan,
        # The contract is packages/contracts/openapi.yaml; the generated schema is not served.
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    app.state.deps = resolved
    routers = [
        m.router for m in (sessions, cases, appeals, review, events, webhooks, admin, health)
    ]
    if resolved.dev_oidc is not None:
        routers.append(health.dev_router)
    for router in routers:
        _mount_flat(app, router)
    _assert_policies(app)
    _install_error_handlers(app)
    app.add_middleware(AuthzMiddleware, routes_app=app, deps=resolved)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.web_origin],
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "Last-Event-ID",
            "Cache-Control",
            "Accept",
        ],
        expose_headers=["Idempotent-Replayed", "Retry-After", "RateLimit", "RateLimit-Policy"],
        max_age=600,
    )
    if settings.otel_exporter_otlp_endpoint:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz")
    return app
