"""Integration ranking (FR-5.1): channel fit, segment fit, industry preference. Deterministic, no
model.

Port of the prototype's ``IntegrateAgent.rank`` scoring: ``2 * channel_overlap + (1 if segment
fits else -3) + (2 - 0.5 * preference_index)``. Ties keep catalog order.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from onboardkit_agents.models import IntegrationOption, IntegrationRecommendation
from onboardkit_policy.models import Channel, Segment


class CatalogItem(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def channels(self) -> tuple[Channel, ...]: ...
    @property
    def segments(self) -> tuple[Segment, ...]: ...
    @property
    def effort(self) -> str: ...
    @property
    def time_to_live(self) -> str: ...
    @property
    def description(self) -> str: ...


class ProfileFacts(Protocol):
    @property
    def channels(self) -> tuple[Channel, ...]: ...
    @property
    def segment(self) -> Segment | None: ...


class EmptyCatalogError(ValueError):
    pass


def score_option(item: CatalogItem, profile: ProfileFacts, preferences: Sequence[str]) -> float:
    channel_fit = len(set(item.channels) & set(profile.channels))
    segment_fit = 1 if profile.segment is not None and profile.segment in item.segments else -3
    pref = 2 - 0.5 * list(preferences).index(item.id) if item.id in preferences else 0.0
    return 2 * channel_fit + segment_fit + pref


def rank_integrations(
    profile: ProfileFacts,
    catalog: Sequence[CatalogItem],
    preferences: Sequence[str] = (),
    limit: int = 3,
) -> IntegrationRecommendation:
    if not catalog:
        raise EmptyCatalogError("integration catalog is empty")
    scored = sorted(
        enumerate(catalog), key=lambda e: (-score_option(e[1], profile, preferences), e[0])
    )
    options = [
        IntegrationOption(
            id=item.id,
            name=item.name,
            effort=item.effort,
            time_to_live=item.time_to_live,
            description=item.description,
        )
        for _, item in scored[: max(1, min(limit, 6))]
    ]
    return IntegrationRecommendation(primary=options[0], alternatives=tuple(options[1:]))
