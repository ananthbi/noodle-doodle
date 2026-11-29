"""Webhook signing and verification: pure functions over raw bytes (nothing parsed first).

* Standard Webhooks (https://www.standardwebhooks.com/): `webhook-id`, `webhook-timestamp`,
  `webhook-signature: v1,<base64 HMAC-SHA256("<id>.<ts>.<body>")>`; secret `whsec_<base64 key>`.
  Used by the mock vendor server for PayPal-shaped mock webhooks.
* Persona: `Persona-Signature: t=<unix>,v1=<hex HMAC-SHA256("<t>.<body>")>`, several space-separated
  sets during secret rotation (https://docs.withpersona.com/docs/webhooks-best-practices).

Both enforce a replay window (default 5 minutes, either direction).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import time
from collections.abc import Mapping

REPLAY_WINDOW_S = 300


def _lower(headers: Mapping[str, str]) -> dict[str, str]:
    return {k.lower(): v for k, v in headers.items()}


def _fresh(ts: int, now: float, tolerance_s: int) -> bool:
    return abs(now - ts) <= tolerance_s


def _parse_ts(raw: str | None) -> int | None:
    if raw is None or not raw.isdigit() or len(raw) > 12:
        return None
    return int(raw)


# ---------------------------------------------------------------- Standard Webhooks
def _sw_key(secret: str) -> bytes:
    material = secret.removeprefix("whsec_")
    try:
        return base64.b64decode(material, validate=True)
    except binascii.Error as exc:
        raise ValueError("webhook secret must be whsec_<base64>") from exc


def standard_webhooks_sign(secret: str, msg_id: str, timestamp: int, body: bytes) -> str:
    """Return the `webhook-signature` header value for one key."""
    signed = f"{msg_id}.{timestamp}.".encode() + body
    digest = hmac.new(_sw_key(secret), signed, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode()


def standard_webhooks_headers(
    secret: str, msg_id: str, body: bytes, *, now: float | None = None
) -> dict[str, str]:
    ts = int(time.time() if now is None else now)
    return {
        "webhook-id": msg_id,
        "webhook-timestamp": str(ts),
        "webhook-signature": standard_webhooks_sign(secret, msg_id, ts, body),
    }


def standard_webhooks_verify(
    secret: str,
    headers: Mapping[str, str],
    body: bytes,
    *,
    now: float | None = None,
    tolerance_s: int = REPLAY_WINDOW_S,
) -> bool:
    if not secret:  # an unconfigured (empty) key must never verify anything
        return False
    h = _lower(headers)
    msg_id = h.get("webhook-id")
    ts = _parse_ts(h.get("webhook-timestamp"))
    sig_header = h.get("webhook-signature")
    if not msg_id or ts is None or not sig_header:
        return False
    if not _fresh(ts, time.time() if now is None else now, tolerance_s):
        return False
    expected = standard_webhooks_sign(secret, msg_id, ts, body).split(",", 1)[1]
    for candidate in sig_header.split():
        version, _, sig = candidate.partition(",")
        if version == "v1" and hmac.compare_digest(sig.encode(), expected.encode()):
            return True
    return False


# ---------------------------------------------------------------- Persona
def persona_sign(secret: str, timestamp: int, body: bytes) -> str:
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def persona_verify(
    secret: str,
    headers: Mapping[str, str],
    body: bytes,
    *,
    now: float | None = None,
    tolerance_s: int = REPLAY_WINDOW_S,
) -> bool:
    raw = _lower(headers).get("persona-signature")
    if not raw or not secret:  # an unconfigured (empty) key must never verify anything
        return False
    current = time.time() if now is None else now
    for sig_set in raw.split():
        parts = dict(p.partition("=")[::2] for p in sig_set.split(","))
        ts = _parse_ts(parts.get("t"))
        sig = parts.get("v1")
        if ts is None or not sig or not _fresh(ts, current, tolerance_s):
            continue
        expected = persona_sign(secret, ts, body).split("v1=", 1)[1]
        if hmac.compare_digest(sig.encode(), expected.encode()):
            return True
    return False
