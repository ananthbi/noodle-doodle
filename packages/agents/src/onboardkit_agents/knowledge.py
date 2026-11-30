"""What the agents know about the world, taken from the composed policy bundle (ADR-0002).

The offline provider's keywords, the allowed industry ids in the LLM schema, the integration
catalog and the decision templates all come from the pack bundle, so adding an industry pack teaches
intake new keywords with no code change. This module only reads the bundle; it never evaluates
policy.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from onboardkit_agents.models import UNKNOWN_INDUSTRY
from onboardkit_policy.bundle import Bundle
from onboardkit_policy.models import Channel, Segment


@dataclass(frozen=True, slots=True)
class IndustryInfo:
    id: str
    name: str
    keywords: tuple[str, ...]
    integration_preferences: tuple[str, ...] = ()
    #: Pack risk facts used only to break keyword ties toward the more restrictive industry
    #: (the confidence of a tie stays low, so it routes to review either way).
    base_risk: int = 0
    prohibited: bool = False
    requires_review: bool = False

    @property
    def restrictiveness(self) -> tuple[bool, bool, int]:
        return self.prohibited, self.requires_review, self.base_risk


@dataclass(frozen=True, slots=True)
class CountryInfo:
    code: str
    name: str
    currency: str
    keywords: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    id: str
    name: str
    channels: tuple[Channel, ...]
    segments: tuple[Segment, ...]
    effort: str
    time_to_live: str
    description: str


@dataclass(frozen=True, slots=True)
class TemplateInfo:
    text: str
    variables: tuple[str, ...]


def _frozen[K, V](d: Mapping[K, V]) -> Mapping[K, V]:
    return MappingProxyType(dict(d))


@dataclass(frozen=True, slots=True)
class IntakeKnowledge:
    industries: Mapping[str, IndustryInfo]
    segments: Mapping[Segment, tuple[str, ...]]
    countries: Mapping[str, CountryInfo]
    catalog: tuple[CatalogEntry, ...]
    templates: Mapping[str, TemplateInfo] = field(default_factory=lambda: _frozen({}))
    low_confidence_below: float = 0.6
    bundle_hash: str | None = None

    @property
    def industry_ids(self) -> list[str]:
        ids = sorted(self.industries)
        return ids if UNKNOWN_INDUSTRY in ids else [*ids, UNKNOWN_INDUSTRY]

    @classmethod
    def from_bundle(cls, bundle: Bundle) -> IntakeKnowledge:
        industries = {
            i.id: IndustryInfo(
                i.id,
                i.name,
                tuple(i.keywords),
                tuple(i.integration_preferences),
                base_risk=i.base_risk,
                prohibited=i.prohibited,
                requires_review=i.requires_review,
            )
            for i in bundle.industries.values()
        }
        segments = {s.id: tuple(s.keywords) for s in bundle.segments.values()}
        countries: dict[str, CountryInfo] = {}
        for region_id in sorted(bundle.regions):
            for cc, block in bundle.regions[region_id].countries.items():
                countries[cc] = CountryInfo(cc, block.name, block.currency, tuple(block.keywords))
        catalog = tuple(
            CatalogEntry(
                i.id,
                i.name,
                tuple(i.channels),
                tuple(i.segments),
                i.effort,
                i.time_to_live,
                i.description,
            )
            for i in bundle.integrations
        )
        templates = {
            tid: TemplateInfo(t.text, tuple(t.variables))
            for tid, t in bundle.policy.decision_templates.items()
        }
        return cls(
            industries=_frozen(industries),
            segments=_frozen(segments),
            countries=_frozen(countries),
            catalog=catalog,
            templates=_frozen(templates),
            low_confidence_below=bundle.policy.industry_low_confidence_below,
            bundle_hash=bundle.hash,
        )
