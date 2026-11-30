"""Deterministic vendor-sandbox behaviour shared by the in-process mocks and the mock vendor server.

Trigger values work the way vendor sandboxes do (magic inputs select an outcome). All test
inputs are synthetic; nothing here is a real person or a real listed entity.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

STRONG_SANCTIONS_TRIGGERS = ("volkov trading", "sanctioned holdings", "evil corp")
WEAK_SANCTIONS_TRIGGERS = ("volkov",)
STRONG_MATCH_SCORE = 0.97
WEAK_MATCH_SCORE = 0.74

KycOutcome = Literal["approved", "declined", "needs_review"]
KYC_OUTCOMES: tuple[KycOutcome, ...] = ("approved", "declined", "needs_review")


@dataclass(frozen=True)
class SanctionsHit:
    score: float
    match: bool
    secondary: bool
    """A secondary attribute (country/DOB) also matched; only strong triggers set it."""

    def features(self) -> dict[str, float]:
        """OpenSanctions-style match features for the mock server response."""
        feats = {"name_literal_match": self.score}
        if self.secondary:
            feats["country_match"] = 1.0
        return feats


def sanctions_hits(name: str) -> list[SanctionsHit]:
    """Strong trigger -> one strong match; weak -> one review-range match; else none."""
    hay = " ".join(name.lower().split())
    if any(t in hay for t in STRONG_SANCTIONS_TRIGGERS):
        return [SanctionsHit(score=STRONG_MATCH_SCORE, match=True, secondary=True)]
    if any(t in hay for t in WEAK_SANCTIONS_TRIGGERS):
        return [SanctionsHit(score=WEAK_MATCH_SCORE, match=True, secondary=False)]
    return []


def kyb_status(legal_name: str) -> str:
    """Middesk business status for a synthetic legal name."""
    hay = legal_name.lower()
    if "rejected" in hay:
        return "rejected"
    if "shell" in hay:
        return "in_review"
    return "approved"


#: Synthetic legal-name keyword -> NAICS 2022 code returned by the mock KYB vendor (first hit wins).
_KYB_NAICS: tuple[tuple[str, str], ...] = (
    ("cbd", "325411"),
    ("hemp", "325411"),
    ("bakery", "311811"),
    ("taco", "722330"),
    ("cafe", "722515"),
    ("restaurant", "722511"),
    ("kitchen", "722511"),
    ("software", "513210"),
    ("saas", "513210"),
    ("tours", "561520"),
    ("travel", "561510"),
)


def kyb_naics(legal_name: str) -> str | None:
    """NAICS code the mock KYB vendor reports for a synthetic legal name (None = unclassified)."""
    hay = legal_name.lower()
    return next((code for word, code in _KYB_NAICS if word in hay), None)


def tin_verification_status(outcome: KycOutcome) -> str:
    return "failed" if outcome == "declined" else "passed"
