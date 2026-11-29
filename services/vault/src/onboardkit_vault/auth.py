"""Internal service token verification (HS256, `aud` = this service, `sub` = calling service).

M1 stand-in for workload identity (backlog "Shared conventions"); app-level mTLS at the vault
boundary is a later hardening task (ADR-0003). Tokens must be short-lived.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import jwt

MAX_TOKEN_LIFETIME_S = 300
LEEWAY_S = 5


class InternalAuthError(Exception):
    def __init__(self, code: str, status: int = 401) -> None:
        self.code = code
        self.status = status
        super().__init__(code)


def verify_internal_token(
    authorization: str | None,
    *,
    keys: Mapping[str, str],
    audience: str,
    allowed_callers: frozenset[str],
) -> str:
    """Return the verified caller or raise `InternalAuthError`.

    `keys` maps each caller identity to its own HS256 key (threat model T-V1). The caller is the
    identity whose key verified the signature; the `sub` claim must name that same caller, so a
    peer holding only its own key cannot mint a token for another caller.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise InternalAuthError("unauthenticated")
    token = authorization.removeprefix("Bearer ").strip()
    verified: tuple[str, dict[str, Any]] | None = None
    for key_caller, secret in keys.items():
        try:
            claims = jwt.decode(
                token,
                secret,
                algorithms=["HS256"],
                audience=audience,
                leeway=LEEWAY_S,
                options={"require": ["exp", "iat", "sub", "aud"]},
            )
        except jwt.InvalidSignatureError:
            continue
        except jwt.PyJWTError as exc:
            raise InternalAuthError("invalid_token") from exc
        verified = (key_caller, claims)
        break
    if verified is None:
        raise InternalAuthError("invalid_token")
    key_caller, claims = verified
    if int(claims["exp"]) - int(claims["iat"]) > MAX_TOKEN_LIFETIME_S:
        raise InternalAuthError("token_lifetime_too_long")
    caller = claims["sub"]
    if caller != key_caller:
        raise InternalAuthError("caller_key_mismatch", status=403)
    if key_caller not in allowed_callers:
        raise InternalAuthError("caller_not_allowed", status=403)
    return key_caller
