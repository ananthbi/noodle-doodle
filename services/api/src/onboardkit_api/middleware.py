"""Authz + tenant context + rate limit + access log, as one pure ASGI middleware (streaming-safe).

For each HTTP request:
1. Match the route (no match -> fall through to the router's 404/405).
2. Look up its `Access` policy; a matched route without one is denied (deny by default).
3. Verify the bearer with the route's scheme only, then `authorize()`; deny -> problem response.
4. Rate limit per principal (anonymous: per client address, see `ratelimit.client_address`), plus a
   tighter per-address budget for `POST /v1/sessions`. Webhooks get their own generous per-address
   budget (threat model T-W4: a forged-request flood must not drive unbounded vendor verify
   postbacks; vendors retry on 429). Probes are exempt.
5. Bind the tenant context (contextvar + scope state + log context) for the downstream handler.
"""

from __future__ import annotations

import time
from collections.abc import Mapping

import structlog
from starlette.requests import Request
from starlette.routing import Match, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from onboardkit_api.authz import (
    ROUTE_POLICIES,
    Access,
    Allow,
    authorize,
    bearer_token,
    resolve_principal,
)
from onboardkit_api.deps import Deps
from onboardkit_api.problems import problem_response
from onboardkit_api.ratelimit import client_address, rate_limit_headers
from onboardkit_core.auth import MerchantPrincipal, StaffPrincipal, verify_session_token
from onboardkit_core.constants import DEFAULT_TENANT_ID
from onboardkit_core.log import get_logger
from onboardkit_core.tenancy import tenant_context

log = get_logger("onboardkit_api.access")
#: Probes only. Webhooks are limited per address by their own budget (see `__call__`).
RATE_LIMIT_EXEMPT = frozenset({Access.PUBLIC})
SESSION_CREATE_ROUTE = ("POST", "/v1/sessions")


def match_route(app: ASGIApp, scope: Scope) -> tuple[str, Mapping[str, str]] | None:
    router = getattr(app, "router", None)
    for route in getattr(router, "routes", ()):
        if not isinstance(route, Route):
            continue
        match, child = route.matches(scope)
        if match is Match.FULL:
            params = child.get("path_params", {})
            return route.path, {k: str(v) for k, v in params.items()}
    return None


class AuthzMiddleware:
    def __init__(self, app: ASGIApp, *, routes_app: ASGIApp, deps: Deps) -> None:
        self.app = app
        self.routes_app = routes_app
        self.deps = deps

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        method: str = scope["method"]
        matched = match_route(self.routes_app, scope)
        if matched is None:
            await self.app(scope, receive, send)
            return
        template, params = matched
        access = ROUTE_POLICIES.get((method, template))
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        principal = resolve_principal(
            access,
            bearer_token(headers.get("authorization")),
            verify_session=self._verify_session,
            verify_staff=self.deps.verify_staff,
        )
        anonymous_tenant = self._anonymous_tenant(scope)
        staff_tenant = None
        if isinstance(principal, StaffPrincipal) and self.deps.staff_tenant is not None:
            staff_tenant = self.deps.staff_tenant(principal)
        decision = authorize(
            access, principal, params, anonymous_tenant=anonymous_tenant, staff_tenant=staff_tenant
        )
        status_holder = {"status": 0}

        async def send_wrapper(message: Mapping[str, object]) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = int(str(message["status"]))
            await send(dict(message))

        if not isinstance(decision, Allow):
            extra = {"WWW-Authenticate": "Bearer"} if decision.status == 401 else {}
            response = problem_response(decision.code, headers=extra)
            await response(scope, receive, send_wrapper)
            self._access_log(method, template, status_holder["status"], started, None)
            return

        if access not in RATE_LIMIT_EXEMPT:
            addr = client_address(
                scope.get("client"),
                headers,
                trust_fly_client_ip=self.deps.settings.trust_fly_client_ip,
            )
            if access is Access.WEBHOOK:
                rate = await self.deps.webhook_rate_limiter.hit(f"ip:{addr}")
            else:
                key = principal.principal_key if principal is not None else f"ip:{addr}"
                rate = await self.deps.rate_limiter.hit(key)
                if rate.allowed and (method, template) == SESSION_CREATE_ROUTE:
                    rate = await self.deps.session_rate_limiter.hit(f"ip:{addr}")
            if not rate.allowed:
                response = problem_response("rate_limited", headers=rate_limit_headers(rate))
                await response(scope, receive, send_wrapper)
                self._access_log(method, template, 429, started, decision.tenant_id)
                return

        state = scope.setdefault("state", {})
        state["principal"] = decision.principal
        state["tenant_id"] = decision.tenant_id
        log_ctx = {"route": template}
        if decision.tenant_id is not None:
            log_ctx["tenant_id"] = decision.tenant_id
        if "case_id" in params:
            log_ctx["case_id"] = params["case_id"]
        with structlog.contextvars.bound_contextvars(**log_ctx):
            if decision.tenant_id is not None:
                with tenant_context(decision.tenant_id):
                    await self.app(scope, receive, send_wrapper)
            else:
                await self.app(scope, receive, send_wrapper)
        self._access_log(method, template, status_holder["status"], started, decision.tenant_id)

    def _verify_session(self, token: str) -> MerchantPrincipal:
        return verify_session_token(self.deps.settings.secret("session_jwt_secret"), token)

    def _anonymous_tenant(self, scope: Scope) -> str:
        if self.deps.anonymous_tenant is None:
            return DEFAULT_TENANT_ID
        return self.deps.anonymous_tenant(Request(scope))

    @staticmethod
    def _access_log(
        method: str, route: str, status: int, started: float, tenant_id: str | None
    ) -> None:
        log.info(
            "http.request",
            method=method,
            route=route,
            status=status,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
            tenant_id=tenant_id,
        )
