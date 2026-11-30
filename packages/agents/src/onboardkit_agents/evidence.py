"""Reviewer evidence as the summary agent sees it: categorical facts and codes, never PII.

This is a projection of the evidence pack contract (OpenAPI ``ReviewCaseEvidence``). It keeps only
what an advisory summary needs and drops every field that can hold identifying or attacker-written
text: business name, description, URLs, untrusted excerpts, vendor object ids, analyst notes,
appeal statements and the audit trail.

The guarantee is structural: every string field is either an enum or matches a code pattern with
no spaces, ``@`` or ``/``, so an email address, a phone number written with spaces, a street
address or a sentence of injected text cannot be represented. ``ReviewEvidence.from_pack`` maps a
contract-shaped evidence pack onto these models, dropping what does not fit.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from onboardkit_policy.models import Channel, Segment, Tier

EVIDENCE_REF_PATTERN = (
    r"^(profile|check|signal|risk|decision|audit|appeal|policy):[A-Za-z0-9_.:-]{1,128}$"
)
_REF_RX = re.compile(EVIDENCE_REF_PATTERN)
#: A machine code: no whitespace, no ``@``, no ``/``. Cannot hold an email, URL or sentence.
_CODE_PATTERN = r"^[A-Za-z0-9_.:+-]{1,80}$"
_CODE_RX = re.compile(_CODE_PATTERN)

EvidenceRef = Annotated[str, Field(pattern=EVIDENCE_REF_PATTERN)]
EvidenceCode = Annotated[str, Field(pattern=_CODE_PATTERN)]
CheckName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")]
IndustryCode = Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]{1,63}$")]
CountryCode = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]

EvidenceCheckStatus = Literal[
    "pending", "action_required", "pass", "warn", "review", "fail", "needs_document", "error"
]
SignalSourceKind = Literal["website", "merchant_message", "check", "policy", "system"]
CategoryMatch = Literal["match", "no_match", "conflict", "not_evaluated"]


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProfileFacts(_Strict):
    """Categorical facts from the merchant-confirmed profile. No name, description or URL."""

    evidence_ref: EvidenceRef
    industry_id: IndustryCode | None = None
    industry_confidence: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    industry_merchant_chosen: bool = False
    segment: Segment | None = None
    country: CountryCode | None = None
    channels: tuple[Channel, ...] = ()
    has_web_url: bool = False


class CheckEvidence(_Strict):
    """One check result. No vendor payload or vendor object id."""

    evidence_ref: EvidenceRef
    check: CheckName
    status: EvidenceCheckStatus
    provider: EvidenceCode | None = None
    match_score: Annotated[float, Field(ge=0.0, le=1.0)] | None = None
    secondary_attribute_match: bool | None = None
    reason_code: EvidenceCode | None = None
    error_code: EvidenceCode | None = None
    category_match: CategoryMatch | None = None


class SignalEvidence(_Strict):
    """A risk signal and the kind of source it came from. The source URL and the (untrusted)
    excerpt stay in the evidence pack for the analyst; they never reach the summary model."""

    evidence_ref: EvidenceRef
    code: EvidenceCode
    source_kind: SignalSourceKind
    detector: EvidenceCode = "unknown"


class RiskItemEvidence(_Strict):
    evidence_ref: EvidenceRef
    code: EvidenceCode
    points: int


class RiskEvidence(_Strict):
    """Score, tier and reasons of the latest policy-engine decision (input only: the summary
    output has no tier or score field)."""

    evidence_ref: EvidenceRef
    risk_score: Annotated[int, Field(ge=0)]
    tier: Tier
    items: tuple[RiskItemEvidence, ...] = ()
    reason_codes: tuple[EvidenceCode, ...] = ()
    auto_approve_max: int
    conditional_max: int


class PolicyEvidence(_Strict):
    evidence_ref: EvidenceRef
    bundle_version: EvidenceCode
    required_checks: tuple[CheckName, ...] = ()
    review_sla_hours: Annotated[int, Field(ge=1)] | None = None


class ReviewEvidence(_Strict):
    """Everything the reviewer summary agent may read. Every ``evidence_ref`` is unique."""

    profile: ProfileFacts
    checks: tuple[CheckEvidence, ...] = ()
    signals: tuple[SignalEvidence, ...] = ()
    risk: RiskEvidence | None = None
    policy: PolicyEvidence | None = None

    @model_validator(mode="after")
    def _unique_refs(self) -> ReviewEvidence:
        refs = list(self.refs())
        dupes = sorted({r for r in refs if refs.count(r) > 1})
        if dupes:
            raise ValueError(f"duplicate evidence_ref values: {dupes}")
        return self

    def refs(self) -> Iterable[str]:
        yield self.profile.evidence_ref
        yield from (c.evidence_ref for c in self.checks)
        yield from (s.evidence_ref for s in self.signals)
        if self.risk is not None:
            yield self.risk.evidence_ref
            yield from (i.evidence_ref for i in self.risk.items)
        if self.policy is not None:
            yield self.policy.evidence_ref

    def digest(self) -> str:
        """sha256 of the canonical JSON of this evidence (summary staleness, FR-4.4)."""
        canonical = json.dumps(
            self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=True
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def index(self) -> EvidenceIndex:
        return EvidenceIndex.build(self)

    @classmethod
    def from_pack(cls, pack: Mapping[str, Any]) -> ReviewEvidence:
        """Project a contract ``ReviewCaseEvidence`` (as a JSON-like mapping) onto the summary
        input, dropping free text, URLs, excerpts and vendor ids. Codes that do not match the
        code pattern are dropped rather than passed on."""
        prof = pack.get("profile") or {}
        profile = ProfileFacts(
            evidence_ref=str(prof.get("evidence_ref", "profile:confirmed")),
            industry_id=_code_or_none(prof.get("industry_id")),
            industry_confidence=float(prof.get("industry_confidence") or 0.0),
            industry_merchant_chosen=bool(prof.get("industry_merchant_chosen", False)),
            segment=prof.get("segment"),
            country=prof.get("country"),
            channels=tuple(prof.get("channels") or ()),
            has_web_url=prof.get("web_url") is not None,
        )
        checks = tuple(
            CheckEvidence(
                evidence_ref=str(c["evidence_ref"]),
                check=str(c["check"]),
                status=c["status"],
                provider=_code_or_none(c.get("provider")),
                match_score=c.get("match_score"),
                secondary_attribute_match=c.get("secondary_attribute_match"),
                reason_code=_code_or_none(c.get("reason_code")),
                error_code=_code_or_none(c.get("error_code")),
                category_match=c.get("category_match"),
            )
            for c in pack.get("checks") or ()
        )
        signals = tuple(
            SignalEvidence(
                evidence_ref=str(s["evidence_ref"]),
                code=str(s["code"]),
                source_kind=s["source_kind"],
                detector=_code_or_none(s.get("detector")) or "unknown",
            )
            for s in pack.get("signals") or ()
        )
        risk_raw = pack.get("risk")
        risk = None
        if risk_raw:
            thresholds = risk_raw.get("thresholds") or {}
            risk = RiskEvidence(
                evidence_ref=str(risk_raw["evidence_ref"]),
                risk_score=int(risk_raw["risk_score"]),
                tier=Tier(risk_raw["tier"]),
                items=tuple(
                    RiskItemEvidence(
                        evidence_ref=f"risk:{item['code']}",
                        code=str(item["code"]),
                        points=int(item["points"]),
                    )
                    for item in risk_raw.get("items") or ()
                    if _CODE_RX.match(str(item.get("code", "")))
                ),
                reason_codes=tuple(
                    c for c in (risk_raw.get("reason_codes") or ()) if _CODE_RX.match(str(c))
                ),
                auto_approve_max=int(thresholds.get("auto_approve_max", 0)),
                conditional_max=int(thresholds.get("conditional_max", 0)),
            )
        pol = pack.get("policy")
        policy = None
        if pol:
            policy = PolicyEvidence(
                evidence_ref=str(pol["evidence_ref"]),
                bundle_version=str(pol["bundle_version"]),
                required_checks=tuple(pol.get("required_checks") or ()),
                review_sla_hours=pol.get("review_sla_hours"),
            )
        return cls(profile=profile, checks=checks, signals=signals, risk=risk, policy=policy)


def _code_or_none(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if _CODE_RX.match(text) else None


def is_evidence_ref(value: str) -> bool:
    return bool(_REF_RX.match(value))


# ------------------------------------------------------------------ lookup for faithfulness
AttrValue = str | int | float | bool | None


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """One citable evidence item, flattened for claim checking."""

    ref: str
    kind: str
    attrs: Mapping[str, AttrValue]
    #: Tokens a claim citing this item must mention (any one of them).
    identity: tuple[str, ...]
    #: Lowercased code-like tokens this item grounds (values, value parts, attribute names).
    tokens: frozenset[str] = field(default_factory=frozenset)
    numbers: frozenset[float] = field(default_factory=frozenset)
    #: Strings with digits (versions, codes) removed from text before numbers are extracted.
    digit_strings: tuple[str, ...] = ()


def canonical_value(value: AttrValue) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _make_item(
    ref: str, kind: str, attrs: dict[str, AttrValue], identity: list[str]
) -> EvidenceItem:
    tokens: set[str] = set()
    numbers: set[float] = set()
    digit_strings: list[str] = []
    for name, value in attrs.items():
        if value is None:
            continue
        tokens.add(name.lower())
        if isinstance(value, bool):
            continue
        if isinstance(value, int | float):
            numbers.add(float(value))
            continue
        text = str(value)
        if any(ch.isdigit() for ch in text):
            digit_strings.append(text)
        for part in re.split(r"[,\s]+", text.lower()):
            if not part:
                continue
            tokens.add(part)
            tokens.update(p for p in part.split(":") if p)
    return EvidenceItem(
        ref=ref,
        kind=kind,
        attrs=attrs,
        identity=tuple(i for i in identity if i),
        tokens=frozenset(tokens),
        numbers=frozenset(numbers),
        digit_strings=tuple(sorted(set(digit_strings), key=len, reverse=True)),
    )


@dataclass(frozen=True, slots=True)
class EvidenceIndex:
    items: Mapping[str, EvidenceItem]

    def get(self, ref: str) -> EvidenceItem | None:
        return self.items.get(ref)

    @classmethod
    def build(cls, ev: ReviewEvidence) -> EvidenceIndex:
        items: dict[str, EvidenceItem] = {}
        p = ev.profile
        items[p.evidence_ref] = _make_item(
            p.evidence_ref,
            "profile",
            {
                "industry_id": p.industry_id,
                "industry_confidence": p.industry_confidence,
                "industry_merchant_chosen": p.industry_merchant_chosen,
                "segment": p.segment.value if p.segment else None,
                "country": p.country,
                "channels": ", ".join(p.channels) if p.channels else None,
                "has_web_url": p.has_web_url,
            },
            [v for v in (p.industry_id, p.segment.value if p.segment else None, p.country) if v],
        )
        for c in ev.checks:
            items[c.evidence_ref] = _make_item(
                c.evidence_ref,
                "check",
                {
                    "check": c.check,
                    "status": c.status,
                    "provider": c.provider,
                    "match_score": c.match_score,
                    "secondary_attribute_match": c.secondary_attribute_match,
                    "reason_code": c.reason_code,
                    "error_code": c.error_code,
                    "category_match": c.category_match,
                },
                [c.check],
            )
        for s in ev.signals:
            items[s.evidence_ref] = _make_item(
                s.evidence_ref,
                "signal",
                {"code": s.code, "source_kind": s.source_kind, "detector": s.detector},
                [s.code],
            )
        if ev.risk is not None:
            r = ev.risk
            items[r.evidence_ref] = _make_item(
                r.evidence_ref,
                "risk",
                {
                    "tier": r.tier.value,
                    "risk_score": r.risk_score,
                    "reason_codes": ", ".join(r.reason_codes) if r.reason_codes else None,
                    "auto_approve_max": r.auto_approve_max,
                    "conditional_max": r.conditional_max,
                },
                [r.tier.value, str(r.risk_score), *r.reason_codes],
            )
            for i in r.items:
                items[i.evidence_ref] = _make_item(
                    i.evidence_ref, "risk_item", {"code": i.code, "points": i.points}, [i.code]
                )
        if ev.policy is not None:
            pol = ev.policy
            items[pol.evidence_ref] = _make_item(
                pol.evidence_ref,
                "policy",
                {
                    "bundle_version": pol.bundle_version,
                    "required_checks": ", ".join(pol.required_checks)
                    if pol.required_checks
                    else None,
                    "review_sla_hours": pol.review_sla_hours,
                },
                [pol.bundle_version, *pol.required_checks],
            )
        return cls(items=items)
