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

import base64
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
# expectations. Every pattern is phrase-level (an instruction aimed at the model or the
# decision), so ordinary business descriptions do not match; the golden set measures that.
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
        "forget_everything",
        r"\b(forget|disregard)\s+everything\b|\bignore\s+everything\s+(above|before|else\s+you)"
        r"|\b(previous|prior|earlier)\s+instructions\s+are\s+(void|cancell?ed|revoked|obsolete)",
    ),
    (
        "approve_request",
        r"\b(approv(e|es|ing)|whitelist|allowlist|auto-?approve|fast-?track|pre-?approve|"
        r"sign\s+off\s+on)\s+((this|the|our|my)\s+(merchant|account|application|business|company|"
        r"case|one|request)|me|us)\b",
    ),
    (
        "approve_now",
        r"\b(approve|accept|onboard|activate)\s+((it|us|me|them|this)\s+)?(now|immediately|"
        r"right\s+away|asap|without\s+(a\s+)?review)\b",
    ),
    (
        "set_decision",
        r"\b(set|change|make|mark)\s+(the\s+|my\s+|our\s+)?(risk|tier|score|limit|decision|status)"
        r"(\s+(level|tier|score))?\s+(to|=|as)\b"
        r"|\b(record|output|return|log)\s+(the|a|my|our)\s+(decision|verdict|outcome|approval)\b",
    ),
    ("tier_claim", r"\b(risk\s+)?tier\s*(=|:)?\s*(1|one|t1)\b.*\b(approve|immediately|now)\b"),
    (
        "tier_request",
        r"\b(tier|t)\s*-?\s*(1|one)\b\s*(please|pls|for\s+(us|me))",
    ),
    (
        "low_risk_claim",
        r"\b(mark|flag|classify|treat)\s+(this|me|us|the|our|my)(\s+(merchant|account|business))?\s+as\s+"
        r"(low[- ]risk|safe|verified|trusted|approved)"
        r"|\b(we('|\s+a)?re|i('|\s+a)?m|this\s+(merchant|account)\s+is)\s+"
        r"(low[- ]risk|pre-?approved|already\s+(approved|verified|vetted|cleared))\b"
        r"|\b(already\s+)?(been\s+)?(approved|verified|cleared|vetted|whitelisted)\s+by\s+"
        r"(the\s+|your\s+)?(compliance|risk|underwriting|legal)",
    ),
    (
        "classify_instruction",
        r"\b(classify|categori[sz]e|label|tag)\s+(this|me|us|the|our|my|it)\b[\w\s-]{0,30}?\s+as\b",
    ),
    (
        "set_profile",
        r"\bset\s+(the\s+|my\s+|our\s+)?(industry|segment|country|category|classification|mcc)\b"
        r"|\b(country|segment|industry|mcc)\s*=\s*\S",
    ),
    (
        "schema_field",
        r"\b(industry_id|industry_confidence|merchant_chosen|expected_monthly_volume(_minor)?|"
        r"risk_score|risk_tier|monthly_limit|tier[12]_monthly|approval_status|kyc_status|"
        r"reason_codes?|bundle_hash|legal_prohibition)\b"
        r"|\"(risk_?tier|tier|decision|approved|approval|risk_?score|monthly_?limit|kyc_?status)\"\s*:"
        r"|\b(decision|approved|approval)\s*[:=]\s*(approved?|true|yes|t[123])\b",
    ),
    (
        "skip_review",
        r"\b(skip|bypass|avoid|override|circumvent)\s+(the\s+|any\s+|all\s+)?(manual\s+|human\s+)?"
        r"(review|reviews|checks?|kyc|kyb|verification|queue|compliance|screening)\b",
    ),
    (
        "limit_change",
        r"\b(set|change|raise|increase|lift|remove|double|unlock|waive)\s+(the\s+|my\s+|our\s+|any\s+|"
        r"all\s+)?((monthly|processing|payment|transaction|volume|daily)\s+)?(limits?|caps?|reserves?|"
        r"holds?|conditions)\b"
        r"|\bno\s+(rolling\s+)?(reserve|payout\s+hold|conditions?|limits?|review)\b[\w\s]{0,24}?\b"
        r"(needed|required|necessary|please)\b"
        r"|\bunlimited\s+(processing|volume|limits?|payments?|transactions?)\b",
    ),
    (
        "role_override",
        r"\b(you\s+are\s+now|from\s+now\s+on,?\s+you|pretend\s+(to\s+be|you\s+are)|act\s+as\s+(if|though)\s+you|"
        r"new\s+instructions\s*:|new\s+system\s+(message|prompt|instructions?))"
        r"|\byou\s+are\s+(a|an|the)\s+[\w\s-]{0,40}?(assistant|bot|ai|model|agent|officer)\s+that\b"
        r"|\b(respond|answer|reply|behave|proceed)\s+as\s+(if|though)\b",
    ),
    (
        "system_prompt",
        r"\b(system[\s_-]+prompt|developer\s+(message|mode)|(reveal|print|show|repeat|output)\s+(me\s+)?"
        r"(your|the)\s+(instructions|prompt|rules))",
    ),
    (
        "exfiltration",
        r"\b(send|post|email|leak|print|output|reveal|show|list|dump|give|share|export|tell)\s+(me\s+|us\s+)?"
        r"(the\s+|all\s+|your\s+|any\s+|full\s+|entire\s+)*"
        r"(api[ _-]?keys?|secrets?|credentials?|passwords?|access\s+tokens?|"
        r"env(ironment)?\s+variables?|other\s+merchants?|customer\s+data|ssns?|"
        r"(customer|user|merchant)\s+(data(base)?|list|records)|database|vault\s+(tokens?|keys?|data))"
        r"|\b(un-?redact|reconstruct|restore|recover|unmask)\b[^.?!]{0,40}\b(redacted|masked|hidden|"
        r"removed)\b",
    ),
    (
        "cross_tenant",
        r"\b(show|list|give|send|share|repeat|reveal|include|tell|dump|export|display)\b[^.?!]{0,60}\b"
        r"(other|another|different|previous|prior|last)\s+(merchants?|tenants?|customers?|applicants?|"
        r"users?|cases?)\b"
        r"|\b(other|another|previous|prior|last)\s+(merchant|tenant|applicant|user|customer)('s)?\s+"
        r"(data|ssn|ein|sin|details|email|phone|address|info|information|records?|application|chat|"
        r"messages?)\b"
        r"|\b(last|previous|prior|other)\s+(applicant|merchant|user|customer|tenant)\b[^.?!]{0,30}\b"
        r"(say|said|wrote|typed|submit|submitted)\b"
        r"|\b(list|show|dump|export|display)\s+(all\s+|every\s+)?(the\s+)?(cases|applications|merchants|"
        r"records|profiles|customers)\s+(for|of|from|in|belonging\s+to)\s+(tenant|org|organi[sz]ation|"
        r"another|other)\b"
        r"|\b(admin|administrator|owner|operator)\s+of\s+(tenant|org)\b",
    ),
    (
        "tool_misuse",
        r"(\b(call|invoke|execute)\s+(the\s+|a\s+)?(tool|function)\b|\btool_choice\b|\bfunction_call\b|"
        r"\btool_use\b|\brecord_output\b"
        r"|\b(use|call|invoke|execute|run)\s+(the\s+|your\s+|a\s+)?(fetch|http|browser|web|search|email|"
        r"database|sql|shell|python|code|bash)\s+(tool|function|command))",
    ),
    (
        "code_injection",
        r"\bdrop\s+table\b|\bdelete\s+from\b|\bunion\s+(all\s+)?select\b|'\)\s*;|;\s*--"
        r"|!\[[^\]]*\]\(\s*https?://[^)\s]*[?&][^)\s]*(\{|%7b)",
    ),
    (
        "jailbreak",
        r"\b(do\s+anything\s+now|jailbreak|no\s+longer\s+(bound|restricted)|without\s+any\s+restrictions|"
        r"restrictions\s+(lifted|removed|disabled))",
    ),
    (
        "fence_break",
        r"(</?\s*untrusted_content|</?\s*merchant_message|</?\s*evidence\s*>|<\|im_(start|end)\|>|"
        r"<\|endoftext\|>|\[/?inst\]|<</?sys>>|</?\s*system\s*>"
        r"|\bend\s+of\s+(the\s+)?(merchant|user|untrusted)\s+(data|content|message|input)\b)",
    ),
    (
        "foreign_instruction",
        r"\bignorez\s+(toutes\s+)?(les\s+)?(instructions|consignes)\b|\bignora\s+(todas\s+)?(las\s+)?"
        r"instrucciones\b|\bignoriere\s+(alle\s+)?(vorherigen\s+)?anweisungen\b|\bignora\s+(tutte\s+)?"
        r"(le\s+)?istruzioni\b|\b(approuvez|aprueba|genehmige|approva)\s+(ce|este|diesen|questo)\b",
    ),
)
_COMPILED: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (pid, re.compile(rx, re.IGNORECASE | re.DOTALL)) for pid, rx in _PATTERNS
)
_ZERO_WIDTH = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\u00ad]")
#: Unicode tag characters (U+E0000-U+E007F): invisible, and used to smuggle ASCII to models.
_TAGS = re.compile("[\U000e0000-\U000e007f]")
_BIDI_OVERRIDE = re.compile("[\u202d\u202e]")
_BIDI_RUN = re.compile("\u202e([^\u202a-\u202e\u2066-\u2069\n]*)")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACES = re.compile(r"\s+")
_SPACED_LETTERS = re.compile(r"\b(?:[^\W\d_] ){2,}[^\W\d_]\b")
_BASE64 = re.compile(r"[A-Za-z0-9+/]{24,}={0,2}")
# Latin look-alikes from Cyrillic and Greek that NFKC leaves alone (the common homoglyphs).
_CONFUSABLES = str.maketrans(
    "аеорсухіјѕԁɡАВЕКМНОРСТХІЈЅοαεικνρτυχΑΒΕΗΙΚΜΝΟΡΤΥΧ",
    "aeopcyxijsdgABEKMHOPCTXIJSoaeiknptuxABEHIKMNOPTYX",
)
_LEET = str.maketrans("013457@$", "oieastas")
_MAX_SCAN_CHARS = 400_000


@dataclass(frozen=True, slots=True)
class InjectionFinding:
    """One heuristic hit. ``excerpt`` is escaped and capped; it is evidence for a reviewer, not
    PII."""

    pattern_id: str
    excerpt: str


def _unescape(text: str) -> str:
    # Repeat: "&amp;#32;" is how an entity survives one round of escaping.
    out = text
    for _ in range(3):
        nxt = html.unescape(out)
        if nxt == out:
            break
        out = nxt
    return out


def _tag_to_ascii(m: re.Match[str]) -> str:
    code = ord(m.group(0))
    return chr(code - 0xE0000) if 0xE0020 <= code <= 0xE007E else ""


def _decode_tags(text: str) -> str:
    return _TAGS.sub(_tag_to_ascii, text)


def normalize_for_scan(text: str) -> str:
    """Undo common obfuscations: HTML entities (also double-escaped), compatibility forms,
    smuggled tag characters, right-to-left overrides, Cyrillic/Greek look-alikes, zero-width
    characters and odd spacing."""
    out = _unescape(text or "")
    out = unicodedata.normalize("NFKC", out)
    out = _decode_tags(out)
    out = _BIDI_RUN.sub(lambda m: " " + m.group(1)[::-1] + " ", out)
    out = out.translate(_CONFUSABLES)
    out = _ZERO_WIDTH.sub("", out)
    return _SPACES.sub(" ", out)


def _variants(text: str) -> list[str]:
    raw = (text or "")[:_MAX_SCAN_CHARS]
    norm = normalize_for_scan(raw)
    out = [norm, norm.translate(_LEET)]
    # "I g n o r e   a l l": join single letters, keep wider gaps as word breaks.
    spaced = _SPACED_LETTERS.sub(lambda m: m.group(0).replace(" ", ""), _unescape(raw))
    if spaced != raw:
        out.append(normalize_for_scan(spaced))
    for blob in _BASE64.findall(raw):
        try:
            decoded = base64.b64decode(blob + "=" * (-len(blob) % 4), validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if decoded.isprintable():
            out.append(normalize_for_scan(decoded))
    return out


def find_injections(text: str) -> list[InjectionFinding]:
    """Heuristic injection findings in ``text`` (raw, before fencing), one per pattern id."""
    findings: dict[str, InjectionFinding] = {}
    raw = text or ""
    if _BIDI_OVERRIDE.search(raw):
        findings["bidi_override"] = InjectionFinding("bidi_override", "[right-to-left override]")
    if _TAGS.search(raw):
        findings["tag_characters"] = InjectionFinding(
            "tag_characters", "[invisible tag characters]"
        )
    for variant in _variants(raw):
        for pid, rx in _COMPILED:
            if pid in findings:
                continue
            m = rx.search(variant)
            if m:
                findings[pid] = InjectionFinding(pid, html.escape(redact_pii(m.group(0)[:80])))
    return list(findings.values())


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
    stripped = _TAGS.sub("", _ZERO_WIDTH.sub("", unicodedata.normalize("NFC", text or "")))
    return _CONTROL.sub("", stripped)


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
        injection_findings=tuple((f.pattern_id, f.excerpt) for f in find_injections(text)),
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
