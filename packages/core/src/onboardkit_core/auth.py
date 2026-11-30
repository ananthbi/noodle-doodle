"""Token minting and verification (ADR-0010).

* Merchant session JWT: HS256 with SESSION_JWT_SECRET (claims in openapi.yaml `sessionBearer`).
* Internal service token: HS256, `sub` = caller, `aud` = target, 60 s TTL. Vault tokens use a
  per-caller key (VAULT_API_SECRET from the api, VAULT_WORKER_SECRET from the worker; the vault
  binds `sub` to the key that verified it); fetcher tokens use FETCHER_INTERNAL_SECRET. So the
  fetcher (which parses untrusted content) cannot mint tokens the vault accepts, and api and
  worker cannot impersonate each other at the vault.
  The M1 stand-in for workload identity (ADR-0003).
* Staff OIDC access token: RS256/ES256 from OIDC_ISSUER, audience OIDC_AUDIENCE, verified against
  JWKS.
  In ENV=local|test a process-local dev JWKS (`DevOidc`) issues and verifies tokens; nothing else
  does.

All verification failures raise `AuthError` with a generic message (no detail leaks to clients).
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import PyJWK, PyJWKClient

from onboardkit_core.constants import (
    INTERNAL_TOKEN_TTL_SECONDS,
    ROLE_MERCHANT,
    SESSION_JWT_AUDIENCE,
    SESSION_JWT_ISSUER,
    SESSION_TTL_SECONDS,
)
from onboardkit_core.ids import is_valid_id, new_id

ServiceName = Literal["api", "worker", "vault", "fetcher"]
_LEEWAY_S: Final = 5
_ASYMMETRIC_ALGS: Final = ["RS256", "ES256"]


class AuthError(Exception):
    """Credentials missing, malformed, expired or not acceptable."""


# ---------------------------------------------------------------- principals


@dataclass(frozen=True, slots=True)
class MerchantPrincipal:
    merchant_id: str
    tenant_id: str
    case_id: str
    claimed: bool
    jti: str
    kind: Literal["merchant"] = "merchant"

    @property
    def principal_key(self) -> str:
        return self.merchant_id

    @property
    def roles(self) -> frozenset[str]:
        return frozenset({ROLE_MERCHANT})


@dataclass(frozen=True, slots=True)
class StaffPrincipal:
    subject: str
    roles: frozenset[str]
    tenant_id: str | None = None
    kind: Literal["staff"] = "staff"
    #: IdP organization id (Auth0 `org_id`); the api maps it to a tenant server-side.
    org_id: str | None = None

    @property
    def principal_key(self) -> str:
        return f"staff:{self.subject}"


@dataclass(frozen=True, slots=True)
class ServicePrincipal:
    service: str
    audience: str
    kind: Literal["service"] = "service"


# ---------------------------------------------------------------- merchant sessions


@dataclass(frozen=True, slots=True)
class IssuedSession:
    token: str
    expires_at: int
    jti: str


def mint_session_token(
    secret: str,
    *,
    merchant_id: str,
    tenant_id: str,
    case_id: str,
    claimed: bool = False,
    now: int | None = None,
    ttl_s: int = SESSION_TTL_SECONDS,
) -> IssuedSession:
    iat = int(time.time()) if now is None else now
    jti = new_id("tok")
    claims = {
        "iss": SESSION_JWT_ISSUER,
        "aud": SESSION_JWT_AUDIENCE,
        "sub": merchant_id,
        "tid": tenant_id,
        "cid": case_id,
        "role": ROLE_MERCHANT,
        "claimed": claimed,
        "iat": iat,
        "exp": iat + ttl_s,
        "jti": jti,
    }
    return IssuedSession(jwt.encode(claims, secret, algorithm="HS256"), iat + ttl_s, jti)


def verify_session_token(secret: str, token: str) -> MerchantPrincipal:
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            audience=SESSION_JWT_AUDIENCE,
            issuer=SESSION_JWT_ISSUER,
            leeway=_LEEWAY_S,
            options={"require": ["exp", "iat", "sub", "aud", "iss", "jti"]},
        )
    except jwt.PyJWTError as exc:
        raise AuthError("invalid session token") from exc
    sub, tid, cid = claims.get("sub"), claims.get("tid"), claims.get("cid")
    if (
        claims.get("role") != ROLE_MERCHANT
        or not isinstance(sub, str)
        or not isinstance(tid, str)
        or not isinstance(cid, str)
        or not is_valid_id("mrc", sub)
        or not is_valid_id("ten", tid)
        or not is_valid_id("case", cid)
    ):
        raise AuthError("invalid session claims")
    return MerchantPrincipal(
        merchant_id=sub,
        tenant_id=tid,
        case_id=cid,
        claimed=bool(claims.get("claimed", False)),
        jti=str(claims["jti"]),
    )


# ---------------------------------------------------------------- internal service tokens


def mint_internal_token(
    secret: str, *, caller: ServiceName, audience: ServiceName, now: int | None = None
) -> str:
    iat = int(time.time()) if now is None else now
    claims = {
        "sub": caller,
        "aud": audience,
        "iat": iat,
        "exp": iat + INTERNAL_TOKEN_TTL_SECONDS,
        "jti": new_id("tok"),
    }
    return jwt.encode(claims, secret, algorithm="HS256")


def verify_internal_token(
    secret: str, token: str, *, audience: ServiceName, allowed_callers: Sequence[str]
) -> ServicePrincipal:
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            audience=audience,
            leeway=_LEEWAY_S,
            options={"require": ["exp", "iat", "sub", "aud"]},
        )
    except jwt.PyJWTError as exc:
        raise AuthError("invalid internal token") from exc
    caller = claims.get("sub")
    if not isinstance(caller, str) or caller not in allowed_callers:
        raise AuthError("caller not allowed")
    return ServicePrincipal(service=caller, audience=audience)


# ---------------------------------------------------------------- staff OIDC


def _roles_from_claims(claims: Mapping[str, Any]) -> frozenset[str]:
    raw = claims.get("roles", claims.get("https://onboardkit.example/roles", []))
    if isinstance(raw, str):
        raw = raw.split()
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(r for r in raw if isinstance(r, str))


@dataclass
class OidcVerifier:
    """Verifies staff access tokens against the issuer's JWKS (cached by PyJWKClient)."""

    issuer: str
    audience: str
    jwks_url: str
    _client: PyJWKClient | None = field(default=None, init=False, repr=False)

    def _signing_key(self, token: str) -> Any:
        if self._client is None:
            self._client = PyJWKClient(self.jwks_url, cache_keys=True, lifespan=300, timeout=3)
        return self._client.get_signing_key_from_jwt(token).key

    def verify(self, token: str) -> StaffPrincipal:
        try:
            key = self._signing_key(token)
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=_ASYMMETRIC_ALGS,
                audience=self.audience,
                issuer=self.issuer,
                leeway=_LEEWAY_S,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
            )
        except (jwt.PyJWTError, OSError) as exc:
            raise AuthError("invalid staff token") from exc
        return _staff_from_claims(claims)


def _staff_from_claims(claims: Mapping[str, Any]) -> StaffPrincipal:
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise AuthError("invalid staff claims")
    tid = claims.get("tid")
    org = claims.get("org_id")
    return StaffPrincipal(
        subject=sub,
        roles=_roles_from_claims(claims),
        tenant_id=tid if isinstance(tid, str) and is_valid_id("ten", tid) else None,
        org_id=org if isinstance(org, str) and 0 < len(org) <= 128 else None,
    )


class DevOidc:
    """Process-local issuer for ENV=local|test: an ephemeral RSA key, never persisted.

    Lets E2E/QA mint `platform_admin` tokens without an IdP. Must never be constructed in
    sandbox/prod
    (the api factory enforces this).
    """

    def __init__(self, issuer: str, audience: str) -> None:
        self.issuer = issuer
        self.audience = audience
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = new_id("tok")
        jwk: dict[str, Any] = jwt.algorithms.RSAAlgorithm.to_jwk(
            self._key.public_key(), as_dict=True
        )
        jwk.update({"kid": self.kid, "use": "sig", "alg": "RS256"})
        self._jwk = jwk

    def jwks(self) -> dict[str, Any]:
        return {"keys": [dict(self._jwk)]}

    def mint(
        self,
        subject: str,
        roles: Sequence[str],
        *,
        ttl_s: int = 900,
        now: int | None = None,
        audience: str | None = None,
        tenant_id: str | None = None,
        org_id: str | None = None,
    ) -> str:
        iat = int(time.time()) if now is None else now
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": audience or self.audience,
            "sub": subject,
            "roles": list(roles),
            "iat": iat,
            "exp": iat + ttl_s,
        }
        if tenant_id is not None:
            claims["tid"] = tenant_id
        if org_id is not None:
            claims["org_id"] = org_id
        return jwt.encode(claims, self._key, algorithm="RS256", headers={"kid": self.kid})

    def verify(self, token: str) -> StaffPrincipal:
        try:
            header = jwt.get_unverified_header(token)
            if header.get("kid") != self.kid:
                raise AuthError("unknown key id")
            key = PyJWK(self._jwk).key
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=self.audience,
                issuer=self.issuer,
                leeway=_LEEWAY_S,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthError("invalid staff token") from exc
        return _staff_from_claims(claims)
