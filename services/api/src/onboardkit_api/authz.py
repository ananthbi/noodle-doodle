"""Central authorization (ADR-0010): deny by default, one table of route policies, object-level
checks.

* Every route must have an entry in `ROUTE_POLICIES`; the app factory refuses to start otherwise,
  and
  the middleware denies (403) any matched route without one.
* `authorize()` is pure and is what the endpoint x role x ownership x tenant test matrix exercises.
* Merchant routes: the session token's `cid` must equal the path `case_id` and its `tid` becomes the
  RLS tenant context. A mismatch returns 404 (no existence oracle), never 403.
* Admin routes: a staff OIDC token with `platform_admin`; anything else authenticated gets 403.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final

from onboardkit_api.problems import ProblemCode
from onboardkit_core.auth import AuthError, MerchantPrincipal, StaffPrincipal
from onboardkit_core.constants import ROLE_PLATFORM_ADMIN


class Access(enum.Enum):
    PUBLIC = "public"  # health probes, dev-only JWKS
    ANONYMOUS_SESSION = "anonymous_session"  # POST /v1/sessions: tenant resolved from the host
    MERCHANT_CASE = "merchant_case"  # session bearer, own case only
    WEBHOOK = "webhook"  # no bearer; vendor signature verified in the handler before parsing
    PLATFORM_ADMIN = "platform_admin"  # staff OIDC bearer with platform_admin


ROUTE_POLICIES: Final[Mapping[tuple[str, str], Access]] = {
    ("POST", "/v1/sessions"): Access.ANONYMOUS_SESSION,
    ("GET", "/v1/cases/{case_id}"): Access.MERCHANT_CASE,
    ("POST", "/v1/cases/{case_id}/messages"): Access.MERCHANT_CASE,
    ("POST", "/v1/cases/{case_id}/confirm"): Access.MERCHANT_CASE,
    ("POST", "/v1/cases/{case_id}/claim"): Access.MERCHANT_CASE,
    ("GET", "/v1/cases/{case_id}/events"): Access.MERCHANT_CASE,
    ("POST", "/v1/webhooks/{vendor}"): Access.WEBHOOK,
    ("GET", "/v1/admin/tenants"): Access.PLATFORM_ADMIN,
    ("POST", "/v1/admin/tenants"): Access.PLATFORM_ADMIN,
    ("GET", "/healthz"): Access.PUBLIC,
    ("GET", "/readyz"): Access.PUBLIC,
    # Registered only when ENV=local|test (DevOidc).
    ("GET", "/dev-oidc/.well-known/jwks.json"): Access.PUBLIC,
    ("POST", "/dev-oidc/token"): Access.PUBLIC,
}

Principal = MerchantPrincipal | StaffPrincipal


@dataclass(frozen=True, slots=True)
class Allow:
    principal: Principal | None
    #: RLS tenant for the request; None for platform/public routes.
    tenant_id: str | None


@dataclass(frozen=True, slots=True)
class Deny:
    status: int
    code: ProblemCode


AuthzDecision = Allow | Deny

_UNAUTHENTICATED: Final = Deny(401, "unauthenticated")
_FORBIDDEN: Final = Deny(403, "forbidden")
_NOT_FOUND: Final = Deny(404, "not_found")


def authorize(
    access: Access | None,
    principal: Principal | None,
    path_params: Mapping[str, str],
    *,
    anonymous_tenant: str,
) -> AuthzDecision:
    """Pure policy decision for one request."""
    if access is None:
        return _FORBIDDEN
    if access in (Access.PUBLIC, Access.WEBHOOK):
        return Allow(None, None)
    if access is Access.ANONYMOUS_SESSION:
        return Allow(None, anonymous_tenant)
    if access is Access.MERCHANT_CASE:
        if not isinstance(principal, MerchantPrincipal):
            return _UNAUTHENTICATED
        if path_params.get("case_id") != principal.case_id:
            return _NOT_FOUND
        return Allow(principal, principal.tenant_id)
    # Access.PLATFORM_ADMIN
    if not isinstance(principal, StaffPrincipal):
        return _UNAUTHENTICATED
    if ROLE_PLATFORM_ADMIN not in principal.roles:
        return _FORBIDDEN
    return Allow(principal, None)


def bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def resolve_principal(
    access: Access | None,
    token: str | None,
    *,
    verify_session: Callable[[str], MerchantPrincipal],
    verify_staff: Callable[[str], StaffPrincipal],
) -> Principal | None:
    """Verify the bearer with the ONE scheme the route accepts (no scheme confusion)."""
    if token is None:
        return None
    try:
        if access is Access.MERCHANT_CASE:
            return verify_session(token)
        if access is Access.PLATFORM_ADMIN:
            return verify_staff(token)
    except AuthError:
        return None
    return None
