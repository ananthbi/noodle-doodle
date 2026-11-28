"""Internal service token verification (HS256, `aud` = this service, `sub` = calling service).

M1 stand-in for workload identity (backlog "Shared conventions"); app-level mTLS at the vault
boundary is a later hardening task (ADR-0003). Tokens must be short-lived.
"""

from __future__ import annotations

import jwt

MAX_TOKEN_LIFETIME_S = 300
LEEWAY_S = 5


class InternalAuthError(Exception):
    def __init__(self, code: str, status: int = 401) -> None:
        self.code = code
        self.status = status
        super().__init__(code)


def verify_internal_token(
    authorization: str | None, *, secret: str, audience: str, allowed_callers: frozenset[str]
) -> str:
    """Return the verified caller (`sub`) or raise `InternalAuthError`."""
    if not authorization or not authorization.startswith("Bearer "):
        raise InternalAuthError("unauthenticated")
    token = authorization.removeprefix("Bearer ").strip()
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            audience=audience,
            leeway=LEEWAY_S,
            options={"require": ["exp", "iat", "sub", "aud"]},
        )
    except jwt.PyJWTError as exc:
        raise InternalAuthError("invalid_token") from exc
    if int(claims["exp"]) - int(claims["iat"]) > MAX_TOKEN_LIFETIME_S:
        raise InternalAuthError("token_lifetime_too_long")
    caller = claims["sub"]
    if not isinstance(caller, str) or caller not in allowed_callers:
        raise InternalAuthError("caller_not_allowed", status=403)
    return caller
