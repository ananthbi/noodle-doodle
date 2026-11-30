"""Explicit dependency container for the api (constructed in `app.build_deps`, replaced by fakes in
unit tests)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

from fastapi import Request

from onboardkit_api.eventbus import EventBus
from onboardkit_api.ratelimit import NoopRateLimiter, RateLimiter
from onboardkit_api.store import Store
from onboardkit_api.vault_client import VaultClient
from onboardkit_api.webhooks import WebhookSource
from onboardkit_api.workflows import WorkflowGateway
from onboardkit_core.auth import DevOidc, MerchantPrincipal, StaffPrincipal
from onboardkit_core.settings import Settings


@dataclass
class Deps:
    settings: Settings
    store: Store
    workflows: WorkflowGateway
    bus: EventBus
    vault: VaultClient
    webhook_sources: Mapping[str, WebhookSource]
    verify_staff: Callable[[str], StaffPrincipal]
    dev_oidc: DevOidc | None = None
    rate_limiter: RateLimiter = field(default_factory=NoopRateLimiter)
    #: Tighter per-address budget for anonymous `POST /v1/sessions` (creates rows + a workflow).
    session_rate_limiter: RateLimiter = field(default_factory=NoopRateLimiter)
    #: Generous per-address budget for `/v1/webhooks/*`, checked before signature verification.
    webhook_rate_limiter: RateLimiter = field(default_factory=NoopRateLimiter)
    #: Resolves the tenant for anonymous sessions from the request host (M1: always ten_default).
    anonymous_tenant: Callable[[Request], str] | None = None
    #: Maps a verified staff token (IdP organization) to its tenant; None = no tenant (403).
    staff_tenant: Callable[[StaffPrincipal], str | None] | None = None
    on_shutdown: list[Callable[[], Awaitable[None]]] = field(default_factory=list)


def get_deps(request: Request) -> Deps:
    deps: Deps = request.app.state.deps
    return deps


def merchant(request: Request) -> MerchantPrincipal:
    """The merchant principal set by the authz middleware (routes with Access.MERCHANT_CASE)."""
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, MerchantPrincipal):  # pragma: no cover - middleware guarantees it
        raise RuntimeError("merchant route without merchant principal")
    return principal


def staff(request: Request) -> StaffPrincipal:
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, StaffPrincipal):  # pragma: no cover - middleware guarantees it
        raise RuntimeError("admin route without staff principal")
    return principal


def request_tenant(request: Request) -> str:
    tenant_id = getattr(request.state, "tenant_id", None)
    if not isinstance(tenant_id, str):  # pragma: no cover - middleware guarantees it
        raise RuntimeError("tenant-scoped route without tenant context")
    return tenant_id
