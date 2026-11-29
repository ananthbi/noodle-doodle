"""Vault HTTP service (:8100, internal only; callers `api` and `worker`)."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import TypeVar

import structlog
from fastapi import FastAPI, Header, Path, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text

from onboardkit_providers import Capability, Providers, build_providers
from onboardkit_vault.auth import InternalAuthError, verify_internal_token
from onboardkit_vault.crypto import LocalKek
from onboardkit_vault.db import make_engine
from onboardkit_vault.models import (
    UUID7,
    ForwardRequest,
    ForwardResponse,
    RevealRequest,
    RevealResponse,
    TokenizeRequest,
    TokenizeResponse,
)
from onboardkit_vault.observability import (
    configure_logging,
    configure_tracing,
    tracer,
    vault_duration,
    vault_ops,
)
from onboardkit_vault.service import VaultError, VaultService
from onboardkit_vault.settings import VaultSettings

log = structlog.get_logger("onboardkit_vault")
ALLOWED_CALLERS = frozenset({"api", "worker"})
VAULT_PROVIDER_NEEDS: frozenset[Capability] = frozenset({"sanctions", "kyb"})
NO_STORE = {"Cache-Control": "no-store"}
T = TypeVar("T")


def _problem(status: int, code: str, title: str) -> JSONResponse:
    return JSONResponse(
        {
            "type": f"https://onboardkit.example/problems/{code}",
            "title": title,
            "status": status,
            "code": code,
        },
        status_code=status,
        media_type="application/problem+json",
        headers=NO_STORE,
    )


def create_app(
    settings: VaultSettings | None = None,
    *,
    service: VaultService | None = None,
    providers: Providers | None = None,
) -> FastAPI:
    cfg = settings or VaultSettings()
    configure_logging()
    engine = make_engine(cfg.vault_database_url)
    # Least privilege (threat model D4): the vault only forwards to sanctions and KYB vendors.
    owned_providers = providers or build_providers(needs=VAULT_PROVIDER_NEEDS)
    svc = service or VaultService(
        engine,
        LocalKek(cfg.dev_kek()),
        sanctions=owned_providers.sanctions,
        kyb=owned_providers.kyb,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await owned_providers.aclose()
        await engine.dispose()

    app = FastAPI(
        title="OnboardKit vault", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    configure_tracing(app, "onboardkit-vault")

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, __: RequestValidationError) -> JSONResponse:
        return _problem(422, "validation_failed", "Invalid request")  # never echo values

    @app.exception_handler(InternalAuthError)
    async def _auth(_: Request, exc: InternalAuthError) -> JSONResponse:
        return _problem(exc.status, exc.code, "Internal authentication failed")

    @app.exception_handler(VaultError)
    async def _vault(_: Request, exc: VaultError) -> JSONResponse:
        return _problem(exc.status, exc.code, "Vault request refused")

    caller_keys = cfg.caller_keys()

    def caller_of(authorization: str | None) -> str:
        return verify_internal_token(
            authorization,
            keys=caller_keys,
            audience="vault",
            allowed_callers=ALLOWED_CALLERS,
        )

    async def observed(operation: str, caller: str, work: Awaitable[T], **attrs: str) -> T:
        started = time.perf_counter()
        outcome, code = "ok", ""
        with tracer.start_as_current_span(
            f"vault.{operation}", attributes={"vault.caller": caller, **attrs}
        ) as span:
            try:
                return await work
            except VaultError as exc:
                outcome, code = "refused", exc.code
                span.set_attribute("vault.code", exc.code)
                raise
            finally:
                ms = (time.perf_counter() - started) * 1000
                vault_ops.add(1, {"operation": operation, "outcome": outcome})
                vault_duration.record(ms, {"operation": operation})
                log.info(
                    "vault.op",
                    operation=operation,
                    caller=caller,
                    outcome=outcome,
                    code=code or None,
                    duration_ms=round(ms, 1),
                    **attrs,
                )

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:  # readiness reports, never raises
            return _problem(503, "dependency_unavailable", "Vault database unavailable")
        return JSONResponse({"status": "ready"})

    @app.post("/internal/v1/tokens", status_code=201, response_model=TokenizeResponse)
    async def tokens(
        body: TokenizeRequest, authorization: str | None = Header(default=None)
    ) -> TokenizeResponse:
        caller = caller_of(authorization)
        token = await observed(
            "tokenize",
            caller,
            svc.tokenize(body.tenant_id, body.subject_id, body.field, body.value),
            field=body.field,
        )
        return TokenizeResponse(token=token)

    @app.post("/internal/v1/reveal", response_model=RevealResponse)
    async def reveal(
        body: RevealRequest, response: Response, authorization: str | None = Header(default=None)
    ) -> RevealResponse:
        caller = caller_of(authorization)
        value = await observed(
            "reveal",
            caller,
            svc.reveal(caller, body.tenant_id, body.token, body.purpose),
            purpose=body.purpose,
        )
        response.headers.update(NO_STORE)
        return RevealResponse(value=value)

    @app.post("/internal/v1/forward", response_model=ForwardResponse)
    async def forward(
        body: ForwardRequest, authorization: str | None = Header(default=None)
    ) -> ForwardResponse:
        caller = caller_of(authorization)
        result = await observed(
            "forward",
            caller,
            svc.forward(
                caller, body.tenant_id, body.vendor, body.operation, body.tokens, body.params
            ),
            vendor=body.vendor,
        )
        return ForwardResponse(vendor_response=result)

    @app.delete("/internal/v1/subjects/{tenant_id}/{subject_id}", status_code=204)
    async def shred(
        tenant_id: str = Path(pattern=rf"^ten_(default|{UUID7})$"),
        subject_id: str = Path(pattern=rf"^mrc_{UUID7}$"),
        authorization: str | None = Header(default=None),
    ) -> Response:
        caller = caller_of(authorization)
        await observed("shred_subject", caller, svc.shred_subject(caller, tenant_id, subject_id))
        return Response(status_code=204)

    return app
