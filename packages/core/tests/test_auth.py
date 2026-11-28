from __future__ import annotations

import time

import jwt
import pytest

from onboardkit_core.auth import (
    AuthError,
    DevOidc,
    mint_internal_token,
    mint_session_token,
    verify_internal_token,
    verify_session_token,
)
from onboardkit_core.ids import new_id

SECRET = "s" * 40
OTHER = "o" * 40


def _session(**overrides: object) -> str:
    return mint_session_token(
        SECRET,
        merchant_id=str(overrides.get("merchant_id", new_id("mrc"))),
        tenant_id=str(overrides.get("tenant_id", "ten_default")),
        case_id=str(overrides.get("case_id", new_id("case"))),
        now=overrides.get("now"),  # type: ignore[arg-type]
    ).token


def test_session_roundtrip() -> None:
    mrc, case = new_id("mrc"), new_id("case")
    issued = mint_session_token(SECRET, merchant_id=mrc, tenant_id="ten_default", case_id=case)
    p = verify_session_token(SECRET, issued.token)
    assert (p.merchant_id, p.tenant_id, p.case_id, p.claimed) == (mrc, "ten_default", case, False)
    assert issued.expires_at - int(time.time()) > 23 * 3600


def test_session_wrong_secret_rejected() -> None:
    with pytest.raises(AuthError):
        verify_session_token(OTHER, _session())


def test_session_expired_rejected() -> None:
    with pytest.raises(AuthError):
        verify_session_token(SECRET, _session(now=int(time.time()) - 90_000))


def test_session_claims_validated() -> None:
    bad = jwt.encode(
        {
            "iss": "onboardkit-api",
            "aud": "onboardkit-merchant",
            "sub": "not-a-merchant",
            "tid": "ten_default",
            "cid": new_id("case"),
            "role": "merchant",
            "iat": int(time.time()),
            "exp": int(time.time()) + 60,
            "jti": "x",
        },
        SECRET,
        algorithm="HS256",
    )
    with pytest.raises(AuthError):
        verify_session_token(SECRET, bad)


def test_session_alg_none_rejected() -> None:
    token = jwt.encode({"sub": new_id("mrc")}, key="", algorithm="none")
    with pytest.raises(AuthError):
        verify_session_token(SECRET, token)


def test_internal_token_audience_and_caller() -> None:
    token = mint_internal_token(SECRET, caller="api", audience="vault")
    p = verify_internal_token(SECRET, token, audience="vault", allowed_callers=["api", "worker"])
    assert p.service == "api"
    with pytest.raises(AuthError):
        verify_internal_token(SECRET, token, audience="fetcher", allowed_callers=["api"])
    with pytest.raises(AuthError):
        verify_internal_token(SECRET, token, audience="vault", allowed_callers=["worker"])
    expired = mint_internal_token(
        SECRET, caller="api", audience="vault", now=int(time.time()) - 600
    )
    with pytest.raises(AuthError):
        verify_internal_token(SECRET, expired, audience="vault", allowed_callers=["api"])


def test_dev_oidc_roundtrip_and_rejections() -> None:
    dev = DevOidc("http://localhost:8000/dev-oidc", "onboardkit-api")
    token = dev.mint("admin@example.test", ["platform_admin"])
    principal = dev.verify(token)
    assert principal.subject == "admin@example.test"
    assert "platform_admin" in principal.roles
    assert dev.jwks()["keys"][0]["kid"] == dev.kid

    other = DevOidc("http://localhost:8000/dev-oidc", "onboardkit-api")
    with pytest.raises(AuthError):
        dev.verify(other.mint("x", ["platform_admin"]))  # different key / kid
    with pytest.raises(AuthError):
        dev.verify(dev.mint("x", [], audience="someone-else"))
    with pytest.raises(AuthError):
        dev.verify(dev.mint("x", [], now=int(time.time()) - 10_000))
    with pytest.raises(AuthError):
        dev.verify(_session())  # HS256 merchant token is not a staff token
