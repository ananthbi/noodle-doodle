"""Idempotency-Key handling (draft-ietf-httpapi-idempotency-key-header; data-model.md
"Idempotency").

The key row is inserted in the SAME transaction as the command's writes, so a failed command rolls
the
key back and a concurrent duplicate waits on the row lock, then replays. Side effects that must
happen
after commit (DBOS enqueue/send, Redis publish) are derived from the stored response body and re-run
on replay; they are idempotent themselves (deterministic workflow ids, DBOS send idempotency
keys), so
a client retry after a 503 heals a failed signal.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from onboardkit_api.problems import ProblemError
from onboardkit_api.store import IdemScope, TenantUow
from onboardkit_core.canonical_json import CanonicalizationError, canonicalize

_KEY_RE: Final = re.compile(r'^"?([A-Za-z0-9._:-]{16,253})"?$')
REPLAY_HEADER: Final = "Idempotent-Replayed"


def parse_idempotency_key(raw: str | None) -> str:
    """Accept a bare token or an RFC 9651 sf-string; 400 when missing or malformed."""
    if raw is None or raw == "":
        raise ProblemError("idempotency_key_missing")
    match = _KEY_RE.fullmatch(raw.strip())
    if match is None or (raw.strip().startswith('"') != raw.strip().endswith('"')):
        raise ProblemError("malformed_request", detail="Idempotency-Key is malformed")
    return match.group(1)


def fingerprint_key(secret: str) -> bytes:
    """Derive the fingerprint HMAC key from a server secret (domain-separated)."""
    return hmac.new(secret.encode(), b"onboardkit/idempotency-fingerprint/v1", "sha256").digest()


def stored_key(key: str, secret: str) -> str:
    """The form of an Idempotency-Key persisted in `idempotency_keys.key`: a domain-separated HMAC,
    so a database read does not reveal live keys that a client might still replay."""
    derived = hmac.new(secret.encode(), b"onboardkit/idempotency-key/v1", "sha256").digest()
    return hmac.new(derived, key.encode(), hashlib.sha256).hexdigest()


def request_fingerprint(body: bytes, key: bytes) -> str:
    """Keyed HMAC-SHA256 of the canonical JSON body (whitespace and key order do not matter).

    Keyed, because bodies can hold PII (the claim email) or free text, and a bare SHA-256 stored in
    the core DB would be brute-forceable back to the value.
    """
    material = b""
    if body.strip():
        try:
            material = canonicalize(json.loads(body))
        except (ValueError, CanonicalizationError):
            material = body
    return hmac.new(key, material, hashlib.sha256).hexdigest()


@dataclass(frozen=True, slots=True)
class Fresh:
    """No prior request: run the command, then call `complete`."""


@dataclass(frozen=True, slots=True)
class Replay:
    status: int
    headers: Mapping[str, str]
    body: Mapping[str, Any]


BeginOutcome = Fresh | Replay


async def begin(uow: TenantUow, scope: IdemScope, fingerprint: str) -> BeginOutcome:
    """Claim the key or resolve the prior attempt. Raises 409/422 problems per the draft."""
    if await uow.idem_insert(scope, fingerprint):
        return Fresh()
    existing = await uow.idem_get(scope)
    if existing is None or existing.expires_at <= datetime.now(UTC):
        # Raced with an expiry purge; treat as a conflict and let the client retry.
        raise ProblemError("idempotency_request_in_progress")
    if existing.request_sha256 != fingerprint:
        raise ProblemError("idempotency_key_reused")
    if existing.status != "completed" or existing.response_status is None:
        raise ProblemError("idempotency_request_in_progress")
    return Replay(
        status=existing.response_status,
        headers=dict(existing.response_headers or {}),
        body=dict(existing.response_body or {}),
    )


async def complete(
    uow: TenantUow,
    scope: IdemScope,
    status: int,
    body: Mapping[str, Any],
    headers: Mapping[str, str] | None = None,
) -> None:
    await uow.idem_complete(scope, status, headers or {}, body)
