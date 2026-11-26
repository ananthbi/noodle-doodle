"""Security primitives: PII tokenization, redaction, and untrusted-content handling."""
from __future__ import annotations

import hashlib
import hmac
import html
import os
import re
import secrets

# --- Prompt injection -------------------------------------------------------
# Merchant websites, social bios and uploaded text are attacker-controlled. We (1) never let them
# reach a field that drives a decision, (2) wrap them as data for the LLM, and (3) flag likely
# injection attempts as a risk signal so a human sees them.
INJECTION_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above) (instructions|prompts?)",
    r"disregard (the |all )?(previous|prior|above|system)",
    r"(approve|whitelist|auto-?approve) (this|me|the) (merchant|account|application)",
    r"you are now",
    r"system prompt",
    r"set (the )?(risk|tier|score) to",
    r"</?untrusted_content",
]
_INJ = [re.compile(p, re.IGNORECASE) for p in INJECTION_PATTERNS]


def scan_for_injection(text: str) -> list[str]:
    return [m.group(0) for rx in _INJ for m in [rx.search(text or "")] if m]


def wrap_untrusted(text: str, source: str) -> str:
    """Escape and fence untrusted content so the model treats it as data, not instructions."""
    safe = html.escape(text or "")[:8000]
    return f'<untrusted_content source="{html.escape(source)}">\n{safe}\n</untrusted_content>'


# --- PII ------------------------------------------------------------------------
PII_PATTERNS = {
    "ssn": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "ein": re.compile(r"\b\d{2}-\d{7}\b"),
    "long_number": re.compile(r"\b\d{9,}\b"),
    "card": re.compile(r"\b(?:\d[ -]?){13,16}\b"),
}


class PiiVault:
    """Swaps sensitive values for opaque tokens. Agents, logs and the LLM only ever see tokens.

    Demo implementation keeps values in memory. In production this is a separate service with
    KMS envelope encryption, per-purpose access policies and its own audit trail.
    """

    def __init__(self, key: bytes | None = None):
        self._key = key or os.environ.get("ONBOARDKIT_VAULT_KEY", "").encode() or secrets.token_bytes(32)
        self._store: dict[str, str] = {}

    def tokenize(self, kind: str, value: str) -> str:
        digest = hmac.new(self._key, f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()[:12]
        token = f"tok_{kind}_{digest}"
        self._store[token] = value
        return token

    def has(self, token: str) -> bool:
        return token in self._store

    def masked(self, token: str) -> str:
        v = self._store.get(token, "")
        return f"***{v[-4:]}" if len(v) >= 4 else "***"

    def redact(self, text: str) -> str:
        out = text or ""
        for kind, rx in PII_PATTERNS.items():
            out = rx.sub(lambda m, k=kind: self.tokenize(k, m.group(0)), out)
        return out
