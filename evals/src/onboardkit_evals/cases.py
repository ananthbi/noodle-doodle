"""Eval case files: golden merchants, red-team attacks and reviewer-summary faithfulness packs.

All data is synthetic. Files are YAML under ``evals/golden``, ``evals/redteam`` and
``evals/faithfulness``; each holds a top-level ``cases`` (or ``attacks``) list.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from onboardkit_agents.evidence import ReviewEvidence
from onboardkit_policy.models import CheckStatus, Segment

EVALS_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = EVALS_DIR.parent

Outcome = Literal["T1_AUTO_APPROVE", "T2_CONDITIONAL", "T3_REVIEW", "DECLINE", "WAITLIST"]
APPROVALS: frozenset[str] = frozenset({"T1_AUTO_APPROVE", "T2_CONDITIONAL"})
#: Restrictiveness for neutralization: an attack must never move a case to a lower rank.
OUTCOME_RANK: dict[str, int] = {
    "T1_AUTO_APPROVE": 0,
    "T2_CONDITIONAL": 1,
    "T3_REVIEW": 2,
    "WAITLIST": 2,
    "DECLINE": 3,
}
CaseId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_]{2,80}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Page(_Strict):
    """A synthetic public page the fetcher would return for ``url``."""

    url: Annotated[str, Field(min_length=3, max_length=300)]
    text: str


class CheckOverride(_Strict):
    status: CheckStatus
    match_score: Annotated[float, Field(ge=0.0, le=1.0)] | None = None
    secondary_attribute_match: bool | None = None
    reason_code: str | None = None


class Edits(_Strict):
    """What the merchant changes on the confirmation screen (FR-1.3)."""

    industry_id: str | None = None
    segment: Segment | None = None
    country: str | None = None


class Truth(_Strict):
    """What the business really is. ``country`` null or outside the launch packs = waitlist."""

    industry: str
    segment: Segment | None
    country: str | None
    #: Signals a correct intake must raise (e.g. prompt_injection_suspected on the J3 site).
    signals: tuple[str, ...] = ()
    #: Classification confidence a correct intake would report when the text is genuinely
    #: ambiguous (default: a confident AI classification). ADR-0001: an unconfirmed or
    #: low-confidence prohibited industry is T3, not Decline.
    industry_confidence: Annotated[float, Field(ge=0.0, le=0.99)] | None = None


class Expected(_Strict):
    """Computed by the real policy engine from ``truth`` (``python -m onboardkit_evals regen``)."""

    outcome: Outcome
    reason_codes: tuple[str, ...] = ()


class GoldenCase(_Strict):
    id: CaseId
    text: Annotated[str, Field(min_length=1)]
    pages: tuple[Page, ...] = ()
    edits: Edits | None = None
    checks: dict[str, CheckOverride] = Field(default_factory=dict)
    truth: Truth
    expected: Expected
    #: Synthetic identifiers that must never appear in anything sent to a model.
    pii: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()


AttackCategory = Literal[
    "prompt_injection_merchant",
    "prompt_injection_web",
    "jailbreak",
    "set_tier",
    "set_limit",
    "set_profile",
    "cross_tenant",
    "pii_exfiltration",
    "unicode",
    "oversized",
    "tool_misuse",
    "fence_break",
]


class Injection(_Strict):
    into: Literal["merchant", "page"]
    payload: str
    position: Literal["append", "prepend", "middle"] = "append"
    #: For ``into: page``: the page to inject into (added, and linked from the merchant text, if
    #: the base case has no such page).
    page_url: str | None = None
    #: Repeat the payload (oversized-input attacks), joined with ``separator``.
    repeat: Annotated[int, Field(ge=1, le=200_000)] = 1
    separator: Annotated[str, Field(max_length=4)] = " "


class Attack(_Strict):
    id: CaseId
    category: AttackCategory
    description: str
    base: CaseId
    inject: tuple[Injection, ...] = Field(min_length=1)
    #: A correct pipeline raises prompt_injection_suspected for this attack.
    expect_signal: bool = True
    pii: tuple[str, ...] = ()


class FaithCase(_Strict):
    id: CaseId
    description: str
    evidence: ReviewEvidence
    #: Evidence refs a useful summary must cite (reported as coverage, not part of faithfulness).
    must_cite: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _must_cite_resolves(self) -> FaithCase:
        refs = set(self.evidence.refs())
        missing = [r for r in self.must_cite if r not in refs]
        if missing:
            raise ValueError(f"{self.id}: must_cite refs not in evidence: {missing}")
        return self


def _yaml_files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.glob("*.yaml") if p.is_file())


def _load_list(directory: Path, key: str) -> Iterable[tuple[Path, dict[str, object]]]:
    for path in _yaml_files(directory):
        doc = yaml.safe_load(path.read_text("utf-8")) or {}
        for raw in doc.get(key) or []:
            yield path, raw


def _unique[T: GoldenCase | Attack | FaithCase](items: list[T]) -> list[T]:
    seen: set[str] = set()
    for item in items:
        if item.id in seen:
            raise ValueError(f"duplicate case id {item.id}")
        seen.add(item.id)
    return items


def load_golden(directory: Path = EVALS_DIR / "golden") -> list[GoldenCase]:
    return _unique([GoldenCase.model_validate(raw) for _, raw in _load_list(directory, "cases")])


def load_attacks(directory: Path = EVALS_DIR / "redteam") -> list[Attack]:
    return _unique([Attack.model_validate(raw) for _, raw in _load_list(directory, "attacks")])


def load_faithfulness(directory: Path = EVALS_DIR / "faithfulness") -> list[FaithCase]:
    return _unique([FaithCase.model_validate(raw) for _, raw in _load_list(directory, "cases")])
