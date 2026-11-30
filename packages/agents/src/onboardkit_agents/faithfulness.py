"""Faithfulness checks for reviewer summaries (ADR-0015 gate: >= 95% faithful).

A claim is faithful when:

1. every citation resolves to an ``evidence_ref`` in the pack;
2. (draft claims) every stated fact's value equals the evidence value for that ref and attribute,
   and the claim text restates it; (served claims) the text names every cited item;
3. every number and every code-like token (``snake_case``, tier names) in the text is grounded in
   a cited item, and no check status word contradicts the cited checks;
4. it gives no advice. The copilot describes; it never recommends an outcome, and in particular
   never recommends a decline on an injection signal alone (ADR-0001).

The agent drops claims that fail before serving them (``dropped_claims``). The eval scorer uses
the same functions on what was served and counts a summary with any dropped claim as unfaithful,
so the gate measures the generator, not the filter.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from onboardkit_agents.evidence import (
    EVIDENCE_REF_PATTERN,
    AttrValue,
    EvidenceIndex,
    EvidenceItem,
    ReviewEvidence,
    canonical_value,
)
from onboardkit_agents.summary import FACT_ATTRIBUTES, DraftClaim, ReviewerSummary, SummaryClaim

_INLINE_REF_RX = re.compile(EVIDENCE_REF_PATTERN.strip("^$").replace("(profile", r"\b(profile"))
_NUM_RX = re.compile(r"(?<![\w.:+-])\d+(?:\.\d+)?(?![\w:]|\.\d)")
_SNAKE_RX = re.compile(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+")
_STATUS_WORDS = ("pass", "warn", "fail", "needs_document")
_STATUS_RX = re.compile(r"(?<![\w])(pass|warn|fail|needs_document)(?![\w])", re.IGNORECASE)

ADVICE_RX = re.compile(
    r"\b(recommend\w*|suggest\w*|advis\w*|should|ought\s+to|must)\b"
    r"|\b(decline|reject|deny|approve|block|terminate|offboard|close)\s+(this|the|that)\s+"
    r"(merchant|case|application|business|account)\b"
    r"|\bgrounds\s+(for|to)\b"
    r"|\b(likely|probably|clearly)\s+(fraud\w*|malicious|criminal|illegal|a\s+scam)\b",
    re.IGNORECASE,
)
_TOLERANCE = 1e-9


def has_advice(text: str) -> bool:
    """True when ``text`` recommends or argues for an outcome (decline, approve, block ...)."""
    return bool(ADVICE_RX.search(text))


def _mentions(text: str, value: str) -> bool:
    v = value.strip().lower()
    if not v:
        return False
    rx = rf"(?<![a-z0-9_]){re.escape(v)}(?![a-z0-9_])"
    return re.search(rx, text.lower()) is not None


def _numbers(text: str) -> list[float]:
    return [float(m) for m in _NUM_RX.findall(text)]


def _close(a: float, pool: frozenset[float] | set[float]) -> bool:
    return any(abs(a - b) <= _TOLERANCE for b in pool)


def _strip(text: str, items: Sequence[EvidenceItem]) -> str:
    out = _INLINE_REF_RX.sub(" ", text)
    for item in items:
        for s in item.digit_strings:
            out = re.sub(re.escape(s), " ", out, flags=re.IGNORECASE)
    return out


def grounding_problems(text: str, items: Sequence[EvidenceItem]) -> list[str]:
    """Numbers, code tokens and check-status words in ``text`` must come from the cited items."""
    problems: list[str] = []
    stripped = _strip(text, items)
    numbers: set[float] = set().union(*(i.numbers for i in items)) if items else set()
    for n in _numbers(stripped):
        if not _close(n, numbers):
            problems.append(f"ungrounded_number:{n:g}")
    tokens: set[str] = set().union(*(i.tokens for i in items)) if items else set()
    allowed = tokens | FACT_ATTRIBUTES
    for tok in sorted({t.lower() for t in _SNAKE_RX.findall(stripped)}):
        if tok not in allowed:
            problems.append(f"ungrounded_token:{tok}")
    checks = [i for i in items if i.kind == "check"]
    if checks:
        statuses = {str(i.attrs.get("status")) for i in checks}
        for word in sorted({w.lower() for w in _STATUS_RX.findall(stripped)}):
            if word in _STATUS_WORDS and word not in statuses:
                problems.append(f"contradicted_status:{word}")
    if has_advice(text):
        problems.append("advice")
    return problems


def _fact_value_matches(expected: AttrValue, stated: str) -> bool:
    exp = canonical_value(expected)
    if isinstance(expected, bool):
        s = stated.strip().lower()
        return s in (("true", "yes") if expected else ("false", "no"))
    if isinstance(expected, int | float):
        try:
            return abs(float(stated) - float(expected)) <= _TOLERANCE
        except ValueError:
            return False
    return exp.strip().lower() == stated.strip().lower()


def _value_in_text(expected: AttrValue, stated: str, text: str) -> bool:
    if isinstance(expected, bool):
        words = ("true", "yes") if expected else ("false", "no", "not")
        return any(_mentions(text, w) for w in words)
    if isinstance(expected, int | float):
        return _close(float(expected), set(_numbers(text)))
    return _mentions(text, stated)


def draft_claim_problems(claim: DraftClaim, index: EvidenceIndex) -> list[str]:
    """Problems with one model-written claim; empty means faithful."""
    problems: list[str] = []
    items: list[EvidenceItem] = []
    for fact in claim.facts:
        item = index.get(fact.ref)
        if item is None:
            problems.append(f"unresolved_ref:{fact.ref}")
            continue
        if item not in items:
            items.append(item)
        if fact.attribute not in item.attrs or item.attrs[fact.attribute] is None:
            problems.append(f"no_such_attribute:{fact.ref}.{fact.attribute}")
            continue
        expected = item.attrs[fact.attribute]
        if not _fact_value_matches(expected, fact.value):
            problems.append(f"value_mismatch:{fact.ref}.{fact.attribute}")
        elif not _value_in_text(expected, fact.value, claim.text):
            problems.append(f"value_not_in_text:{fact.ref}.{fact.attribute}")
    problems += grounding_problems(claim.text, items)
    return problems


def served_claim_problems(claim: SummaryClaim, index: EvidenceIndex) -> list[str]:
    """Problems with one served claim (text + citations only); empty means faithful."""
    problems: list[str] = []
    items: list[EvidenceItem] = []
    for ref in claim.citations:
        item = index.get(ref)
        if item is None:
            problems.append(f"unresolved_ref:{ref}")
            continue
        items.append(item)
        if item.identity and not any(_mentions(claim.text, i) for i in item.identity):
            problems.append(f"cited_item_not_named:{ref}")
    problems += grounding_problems(claim.text, items)
    return problems


@dataclass(frozen=True, slots=True)
class SummaryScore:
    faithful: bool
    claims_total: int
    claims_faithful: int
    dropped_claims: int
    cited_refs: frozenset[str]
    problems: tuple[str, ...] = field(default=())


def score_summary(summary: ReviewerSummary, evidence: ReviewEvidence) -> SummaryScore:
    """Faithful iff it has claims, nothing was dropped, and every served claim passes."""
    index = evidence.index()
    problems: list[str] = []
    good = 0
    cited: set[str] = set()
    for n, claim in enumerate(summary.claims):
        cited.update(claim.citations)
        p = served_claim_problems(claim, index)
        if p:
            problems += [f"claim[{n}]:{x}" for x in p]
        else:
            good += 1
    if not summary.claims:
        problems.append("no_claims")
    if summary.dropped_claims:
        problems.append(f"dropped_claims:{summary.dropped_claims}")
    if summary.evidence_sha256 != evidence.digest():
        problems.append("stale_evidence_digest")
    faithful = not problems
    return SummaryScore(
        faithful=faithful,
        claims_total=len(summary.claims) + summary.dropped_claims,
        claims_faithful=good,
        dropped_claims=summary.dropped_claims,
        cited_refs=frozenset(cited),
        problems=tuple(problems),
    )
