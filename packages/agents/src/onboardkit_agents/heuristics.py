"""Deterministic intake heuristics (port of reference-prototype providers/llm.py
``OfflineProvider``).

Keyword data comes from the policy bundle (``IntakeKnowledge``), so a new industry pack teaches
these heuristics new words. Used by ``OfflineProvider`` (tests, evals, CI, keyless demos and as the
fallback whenever a real model call fails validation, times out or is over budget).
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Sequence

from onboardkit_agents.geo import country_from_location
from onboardkit_agents.knowledge import IndustryInfo, IntakeKnowledge
from onboardkit_agents.models import UNKNOWN_INDUSTRY, FencedContent, ProfileExtraction
from onboardkit_policy.models import Channel, Segment

SOCIAL_HOSTS = r"instagram|tiktok|facebook|etsy"

CHANNEL_HINTS: dict[Channel, tuple[str, ...]] = {
    "social": (SOCIAL_HOSTS, r"\bdms?\b", r"link in bio"),
    "website": (
        r"\bwebsite\b",
        r"\bsite\b",
        r"online store",
        rf"https?://(?!(www\.)?({SOCIAL_HOSTS}))",
    ),
    "in_person": (
        r"farmers market",
        r"\bmarkets?\b",
        r"food truck",
        r"in[- ]person",
        r"pop-?ups?",
        r"\bbooth\b",
        r"\bcounter\b",
        r"storefront",
    ),
    "platform": (r"shopify", r"woocommerce", r"squarespace", r"\bwix\b", r"bigcommerce"),
    "api": (r"\bapi\b", r"\bdevelopers?\b", r"\bsdk\b", r"\bsaas\b"),
    "invoice": (r"\bclients?\b", r"\binvoices?\b", r"\bretainer\b", r"\bconsulting\b"),
}
_CHANNEL_RX: dict[Channel, tuple[re.Pattern[str], ...]] = {
    c: tuple(re.compile(p) for p in pats) for c, pats in CHANNEL_HINTS.items()
}

# The lookbehind makes a bare domain start only at a token boundary. Without it, a long run of
# letters ("AAAA...", 100k chars) is re-scanned from every position: quadratic, ~20 s of CPU per
# message (found by the red-team oversized set).
URL_RX = re.compile(
    r"(https?://[^\s<>\"']+|(?<![a-z0-9-])(?:www\.)?[a-z0-9-]+\."
    r"(?:com|io|de|co\.uk|ca|shop|store|us|net|org)(?:/[^\s<>\"']*)?)",
    re.IGNORECASE,
)
#: Only the start of a message is searched for URLs (the model sees 6,000 chars at most).
MAX_URL_SCAN_CHARS = 20_000
_ENTITY_RX = re.compile(
    r"([A-Z][\w'&]+(?:\s+[A-Z][\w'&]+){0,3}\s+(?:GmbH|LLC|Inc\.?|Ltd|Co\.?|Corp\.?|Labs|S\.A\.))"
)
_CALLED_RX = re.compile(r"(?:called|named)\s+[\"']?([A-Z][\w'&]*(?:\s+[A-Z][\w'&]*){0,3})")
_PAGE_TITLE_RX = re.compile(r"^\s*([A-Z][\w']+(?:\s+[A-Z][\w']+){0,3})\s*(?:\||-|\n|$)")
_VOLUME_RX = re.compile(
    r"\$?\s?(\d+(?:\.\d+)?)\s?(k|m)?\s?(?:/|per|a)\s?(?:month|mo)\b", re.IGNORECASE
)
_TRAILING = ".,;:!?)]}\"'"


def _stem(keyword: str) -> str:
    """Drop a plural ``s`` so "cruise" matches "cruises" and "supplements" matches "supplement".

    Words ending in -ss, -us, -is or -as ("class", "saas") and short words are left alone.
    """
    k = keyword.lower().strip()
    if len(k) > 3 and k.endswith("s") and not k.endswith(("ss", "us", "is", "as")):
        return k[:-1]
    return k


def kw_hits(text: str, keywords: Iterable[str]) -> int:
    """Count distinct keywords present as whole words in ``text`` (already lowercased).

    Singular and plural forms count once: "tour" and "tours" are one hit.
    """
    stems = {_stem(k) for k in keywords if k.strip()}
    return sum(1 for s in stems if re.search(rf"(?<![a-z]){re.escape(s)}(?:s|es)?(?![a-z])", text))


def find_urls(text: str) -> list[str]:
    """URLs or bare domains the merchant mentioned, in order, de-duplicated."""
    seen: list[str] = []
    for m in URL_RX.finditer((text or "")[:MAX_URL_SCAN_CHARS]):
        url = m.group(0).rstrip(_TRAILING)
        if url.lower() not in (s.lower() for s in seen):
            seen.append(url)
    return seen


def _tie_key(hits: int, info: IndustryInfo) -> tuple[int, int, int, int, str]:
    prohibited, review, base_risk = info.restrictiveness
    return -hits, -int(prohibited), -int(review), -base_risk, info.id


def _industry(corpus: str, k: IntakeKnowledge) -> tuple[str, float]:
    # Ties go to the more restrictive industry (prohibited, then review-required, then higher
    # base risk), never to an alphabetical accident. A tie has confidence 0.5, so it is reviewed
    # either way; the reviewer and the merchant's confirmation screen see the riskier reading.
    scored = [(kw_hits(corpus, i.keywords), i) for i in k.industries.values() if i.keywords]
    scores = sorted(scored, key=lambda s: _tie_key(*s))
    if not scores or scores[0][0] == 0:
        return UNKNOWN_INDUSTRY, 0.0
    top, top_id = scores[0][0], scores[0][1].id
    runner = scores[1][0] if len(scores) > 1 else 0
    if top == runner:
        return top_id, 0.5
    return top_id, 0.9 if top >= 2 else 0.65


def _segment(own: str, k: IntakeKnowledge) -> Segment | None:
    for seg in (Segment.ENTERPRISE, Segment.SMB, Segment.SOLE_PROP):
        if kw_hits(own, k.segments.get(seg, ())):
            return seg
    return None


#: Multi-country regions whose names contain a country keyword ("america"). Removed before
#: country matching so "we ship across Latin America" is not read as the United States.
_REGION_NAMES = re.compile(r"\b(north|south|central|latin)\s+america\b|\bthe\s+americas\b")


def _country(corpus: str, k: IntakeKnowledge, merchant_text: str = "") -> str | None:
    corpus = _REGION_NAMES.sub(" ", corpus)
    best, best_hits = None, 0
    for cc in sorted(k.countries):
        hits = kw_hits(corpus, k.countries[cc].keywords)
        if hits > best_hits:
            best, best_hits = cc, hits
    # No pack keyword matched: a state or province ("Aurora, IL") still tells us the country.
    return best or country_from_location(merchant_text)


def _channels(corpus: str, url: str | None) -> list[Channel]:
    found: list[Channel] = [
        c for c, rxs in _CHANNEL_RX.items() if any(rx.search(corpus) for rx in rxs)
    ]
    if url and not re.search(SOCIAL_HOSTS, url, re.IGNORECASE) and "website" not in found:
        found.append("website")
    if url and re.search(SOCIAL_HOSTS, url, re.IGNORECASE) and "social" not in found:
        found.append("social")
    return found


def _name(merchant_text: str, url: str | None, pages: Sequence[str]) -> str | None:
    m = _ENTITY_RX.search(merchant_text) or _CALLED_RX.search(merchant_text)
    if m:
        return m.group(1).strip()[:200]
    for page in pages:  # names are descriptive business data; safe to take from public pages
        pm = _ENTITY_RX.search(page) or _PAGE_TITLE_RX.search(page)
        if pm:
            return pm.group(1).strip()[:200]
    if url and re.search(SOCIAL_HOSTS, url, re.IGNORECASE):
        handle = url.rstrip("/").split("/")[-1]
        return handle[:200] or None
    return None


def _volume_minor(merchant_text: str) -> int | None:
    mv = _VOLUME_RX.search(merchant_text)
    if not mv:
        return None
    mult = {"k": 1_000, "m": 1_000_000}.get((mv.group(2) or "").lower(), 1)
    return round(float(mv.group(1)) * mult * 100)


def extract_profile(
    merchant_text: str, pages: Sequence[FencedContent], k: IntakeKnowledge
) -> ProfileExtraction:
    """Deterministic profile extraction. ``merchant_text`` must already be redacted."""
    page_texts = [html.unescape(p.text) for p in pages]
    own = merchant_text.lower()
    corpus = "\n".join([own, *(t.lower() for t in page_texts)])
    industry, conf = _industry(corpus, k)
    urls = find_urls(merchant_text)
    url = urls[0] if urls else None
    description = merchant_text.strip()[:500] or None
    return ProfileExtraction(
        business_name=_name(merchant_text, url, page_texts),
        description=description,
        industry_id=industry,
        industry_confidence=conf,
        segment=_segment(own, k),
        country=_country(corpus, k, merchant_text),
        channels=_channels(corpus, url),
        web_url=url[:2048] if url else None,
        expected_monthly_volume_minor=_volume_minor(merchant_text),
    )
