"""Deterministic idempotency keys: the same logical operation always sends the same key."""

from __future__ import annotations

import hashlib


def idempotency_key(*parts: str) -> str:
    """40 hex chars (fits PayPal-Request-Id's 108-char limit and Persona/Middesk header limits)."""
    return hashlib.sha256("|".join(("onboardkit", *parts)).encode()).hexdigest()[:40]
