"""Liveness/readiness probes and the local/test-only dev OIDC issuer."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from onboardkit_api import __version__
from onboardkit_api.deps import get_deps
from onboardkit_api.http_utils import parse_command
from onboardkit_api.problems import ProblemError

router = APIRouter()
dev_router = APIRouter()

READY_TIMEOUT_S = 1.0


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "api", "version": __version__}


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    deps = get_deps(request)

    async def check(probe: Any) -> bool:
        try:
            return bool(await asyncio.wait_for(probe(), timeout=READY_TIMEOUT_S))
        except Exception:
            return False

    db_ok, redis_ok = await asyncio.gather(check(deps.store.ping), check(deps.bus.ping))
    if not (db_ok and redis_ok):
        raise ProblemError("dependency_unavailable", headers={"Retry-After": "5"})
    return JSONResponse({"status": "ready", "checks": {"database": "ok", "redis": "ok"}})


class DevTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sub: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9|@._:-]+$")
    roles: list[str] = Field(default_factory=list, max_length=10)
    #: Stand-in for the IdP organization (M2 analyst roles are tenant-scoped, ADR-0010).
    tenant_id: str | None = Field(default=None, pattern=r"^ten_[a-z0-9-]{1,64}$")


@dev_router.get("/dev-oidc/.well-known/jwks.json", include_in_schema=False)
async def dev_jwks(request: Request) -> JSONResponse:
    dev = get_deps(request).dev_oidc
    if dev is None:  # pragma: no cover - router only mounted with a DevOidc
        raise ProblemError("not_found")
    return JSONResponse(dev.jwks())


@dev_router.post("/dev-oidc/token", include_in_schema=False)
async def dev_token(request: Request) -> JSONResponse:
    """ENV=local|test only: mint a staff access token for E2E (stand-in for the IdP)."""
    dev = get_deps(request).dev_oidc
    if dev is None:  # pragma: no cover
        raise ProblemError("not_found")
    req, _ = await parse_command(request, DevTokenRequest)
    token = dev.mint(req.sub, req.roles, tenant_id=req.tenant_id)
    return JSONResponse({"access_token": token, "token_type": "Bearer"})
