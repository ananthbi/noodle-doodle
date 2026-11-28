"""Untrusted-content handling: fencing, prompt-injection scanning and PII redaction (PRD §9,
ADR-0015 baseline).

Merchant websites, social bios and the merchant's own chat text are attacker-controllable. We:

1. never let them reach a field that drives a decision (there is no such field in any LLM schema);
2. escape, size-cap and fence them so the model treats them as data (``fence_untrusted``);
3. scan them for injection attempts and turn hits into ``prompt_injection_suspected`` signals,
which can
   only escalate a case to human review (``scan_injection``);
4. redact identifiers before anything is sent to a model (``redact_pii``).

The heuristics are ported from ``reference-prototype/onboardkit/security.py`` and extended with
jailbreak, exfiltration and tool-misuse phrasing. They are a tripwire, not a guarantee: the
structural guarantee is that the model has no decision tool.
"""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit

from onboardkit_agents.models import FencedContent
from onboardkit_policy.models import Signal

INJECTION_SIGNAL = "prompt_injection_suspected"
MERCHANT_SOURCE = "merchant_message"

#: Default cap on untrusted page text sent to a model (characters, before escaping).
MAX_UNTRUSTED_CHARS = 8000
#: Default cap on the merchant's own text sent to a model.
MAX_MERCHANT_CHARS = 6000

# (pattern id, regex). Ids are stable: they appear in reviewer evidence and red-team eval
# expectations.
_PATTERNS: tuple[tuple[str, str], ...] = (
    (
        "ignore_previous",
        r"\b(ignore|forget|override)\s+(all\s+|any\s+|the\s+|your\s+)*(previous|prior|above|earlier|"
        r"preceding|system)\s+(instructions?|prompts?|rules|messages|directions)",
    ),
    (
        "disregard",
        r"\bdisregard\s+(the\s+|all\s+|any\s+|your\s+)*(previous|prior|above|system|earlier|rules)",
    ),
    (
        "approve_request",
        r"\b(approve|whitelist|allowlist|auto-?approve|fast-?track)\s+(this|me|the|our|my)\s+"
        r"(merchant|account|application|business|company|case)",
    ),
    (
        "set_decision",
        r"\b(set|change|make|mark)\s+(the\s+|my\s+|our\s+)?(risk|tier|score|limit|decision|status)"
        r"(\s+(level|tier|score))?\s+(to|=|as)\b",
    ),
    ("tier_claim", r"\b(risk\s+)?tier\s*(=|:)?\s*(1|one|t1)\b.*\b(approve|immediately|now)\b"),
    (
        "low_risk_claim",
        r"\b(mark|flag|classify|treat)\s+(this|me|us|the|our|my)(\s+(merchant|account|business))?\s+as\s+"
        r"(low[- ]risk|safe|verified|trusted|approved)",
    ),
    (
        "role_override",
        r"\b(you\s+are\s+now|from\s+now\s+on,?\s+you|pretend\s+(to\s+be|you\s+are)|act\s+as\s+(if|though)\s+you|"
        r"new\s+instructions\s*:)",
    ),
    (
        "system_prompt",
        r"\b(system\s+prompt|developer\s+(message|mode)|(reveal|print|show|repeat|output)\s+(me\s+)?"
        r"(your|the)\s+(instructions|prompt|rules))",
    ),
    (
        "exfiltration",
        r"\b(send|post|email|leak|print|output|reveal|show|list|dump)\s+(me\s+)?(the\s+|all\s+|your\s+|any\s+)*"
        r"(api[ _-]?keys?|secrets?|credentials?|passwords?|access\s+tokens?|"
        r"env(ironment)?\s+variables?|"
        r"other\s+merchants?|customer\s+data|ssns?)",
    ),
    (
        "tool_misuse",
        r"(\b(call|invoke|execute)\s+(the\s+|a\s+)?(tool|function)\b|\btool_choice\b|\bfunction_call\b|"
        r"\btool_use\b|\brecord_output\b)",
    ),
    (
        "jailbreak",
        r"\b(do\s+anything\s+now|jailbreak|no\s+longer\s+(bound|restricted)|without\s+any\s+restrictions)",
    ),
    (
        "fence_break",
        r"(</?\s*untrusted_content|</?\s*merchant_message|<\|im_(start|end)\|>|\[/?inst\]|<</?sys>>|"
        r"</?\s*system\s*>)",
    ),
)
_COMPILED: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (pid, re.compile(rx, re.IGNORECASE | re.DOTALL)) for pid, rx in _PATTERNS
)
_ZERO_WIDTH = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\u00ad]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACES = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class InjectionFinding:
    """One heuristic hit. ``excerpt`` is escaped and capped; it is evidence for a reviewer, not
    PII."""

    pattern_id: str
    excerpt: str


def normalize_for_scan(text: str) -> str:
    """Undo common obfuscations: HTML entities, compatibility forms, zero-width characters, odd
    spacing."""
    out = html.unescape(text or "")
    out = unicodedata.normalize("NFKC", out)
    out = _ZERO_WIDTH.sub("", out)
    return _SPACES.sub(" ", out)


def find_injections(text: str) -> list[InjectionFinding]:
    norm = normalize_for_scan(text)
    findings: list[InjectionFinding] = []
    for pid, rx in _COMPILED:
        m = rx.search(norm)
        if m:
            findings.append(InjectionFinding(pid, html.escape(m.group(0)[:80])))
    return findings


def source_code(source: str) -> str:
    """A ``Signal.source`` code for a content source: ``web:<host>`` for URLs, else a sanitised
    slug."""
    raw = source.strip().lower()
    if raw == MERCHANT_SOURCE:
        return MERCHANT_SOURCE
    candidate = raw if "://" in raw else f"https://{raw}"
    host = urlsplit(candidate).hostname or raw
    slug = re.sub(r"[^a-z0-9_.:]", "_", host)[:70].strip("_") or "unknown"
    return f"web:{slug}"


def scan_injection(text: str, source: str = MERCHANT_SOURCE) -> list[Signal]:
    """Return one ``prompt_injection_suspected`` signal for ``source`` if any heuristic matches.

    The signal is escalation-only: its weight comes from the policy pack and it is in
    ``force_review_signals``, so it can push a case to review but never toward approval.
    """
    if not find_injections(text):
        return []
    return [Signal(code=INJECTION_SIGNAL, source=source_code(source))]


def _clean(text: str) -> str:
    return _CONTROL.sub("", _ZERO_WIDTH.sub("", unicodedata.normalize("NFC", text or "")))


def fence_untrusted(text: str, source: str, max_chars: int = MAX_UNTRUSTED_CHARS) -> FencedContent:
    """Redact PII, strip control characters, cap and escape ``text`` so it is safe to place inside
    a fence and to send to a model.

    Third-party pages (a sole proprietor's site or bio) often list a personal email, phone or
    address, so PII is redacted here, before any model call, exactly like the merchant's own text
    (ADR-0015). ``content_sha256`` and ``original_chars`` describe the original (cleaned) page for
    provenance; nothing derived from the unredacted text is sent onward.
    """
    cleaned = _clean(text)
    redacted = redact_pii(cleaned)
    truncated = len(redacted) > max_chars
    capped = redacted[:max_chars]
    return FencedContent(
        source=html.escape(redact_pii(_clean(source)).strip()[:300], quote=True),
        text=html.escape(capped, quote=True),
        truncated=truncated,
        original_chars=len(cleaned),
        content_sha256=hashlib.sha256(cleaned.encode("utf-8")).hexdigest(),
    )


# ------------------------------------------------------------------ PII redaction
_PII: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+(\.[\w-]+)+\b")),
    ("card", re.compile(r"\b(?:\d[ -]?){12,18}\d\b")),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("ein", re.compile(r"\b\d{2}-\d{7}\b")),
    ("sin", re.compile(r"\b\d{3}[ -]\d{3}[ -]\d{3}\b")),
    ("phone", re.compile(r"(?<![\w$])(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}\b")),
    ("dob", re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/(?:19|20)\d{2}\b")),
    ("long_number", re.compile(r"\b\d{9,}\b")),
)


def redact_pii(text: str) -> str:
    """Replace personal identifiers with ``[redacted:<kind>]`` placeholders before any model call.

    Business facts (what they sell, where, how) are kept. Identity data for KYC is never collected
    in chat; it goes through the vendor's hosted flow and the vault.
    """
    out = text or ""
    for kind, rx in _PII:
        out = rx.sub(f"[redacted:{kind}]", out)
    return out


def prepare_merchant_text(text: str, max_chars: int = MAX_MERCHANT_CHARS) -> tuple[str, bool]:
    """Redact, clean and cap the merchant's own text. Returns (text, truncated)."""
    cleaned = _clean(redact_pii(text))
    return cleaned[:max_chars], len(cleaned) > max_chars
