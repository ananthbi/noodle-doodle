"""Compose region x country x industry x segment x global policy into an EffectivePolicy (pure)."""

from __future__ import annotations

import math
from collections.abc import Iterable
from fractions import Fraction

from .bundle import Bundle
from .models import EffectivePolicy, LimitsMinor, MerchantProfile, RiskItem, Segment, Unsupported
from .packs import UNKNOWN_INDUSTRY

# A missing segment composes with the segment that requires the most checks. decide() still
# forces T3 (profile_incomplete), so the assumed segment's limits are never granted.
ASSUMED_SEGMENT = Segment.SMB


def _union(*lists: Iterable[str]) -> tuple[str, ...]:
    out: list[str] = []
    for items in lists:
        for item in items:
            if item not in out:
                out.append(item)
    return tuple(out)


def scale_limit(limit_minor: int, multiplier: float) -> int:
    """``limit x multiplier`` rounded down, computed exactly (no binary float drift)."""
    return math.floor(Fraction(limit_minor) * Fraction(str(multiplier)))


def compose(bundle: Bundle, profile: MerchantProfile) -> EffectivePolicy | Unsupported:
    if profile.country is None:
        return Unsupported(reason="country_unsupported", country=None, segment=profile.segment)
    found = bundle.find_country(profile.country)
    if found is None:
        return Unsupported(
            reason="country_unsupported", country=profile.country, segment=profile.segment
        )
    region, block = found
    segment_id = profile.segment if profile.segment is not None else ASSUMED_SEGMENT
    if segment_id not in region.segment_checks:
        return Unsupported(
            reason="segment_unsupported", country=profile.country, segment=profile.segment
        )
    segment = bundle.segments[segment_id.value]

    industry_key = UNKNOWN_INDUSTRY
    if profile.industry_id is not None and profile.industry_id in bundle.industries:
        industry_key = profile.industry_id
    matched = profile.industry_id == industry_key
    industry = bundle.industries[industry_key]

    checks = _union(
        region.base_checks,
        region.segment_checks[segment_id],
        industry.extra_checks,
        block.extra_checks,
        block.segment_checks.get(segment_id, ()),
    )
    breakdown = (
        RiskItem(code=f"industry:{industry.id}", points=industry.base_risk),
        RiskItem(code=f"segment:{segment.id.value}", points=segment.risk),
        RiskItem(code=f"region:{region.id}", points=region.risk),
        RiskItem(code=f"country:{profile.country.lower()}", points=block.risk),
    )
    return EffectivePolicy(
        bundle_hash=bundle.hash,
        bundle_version=bundle.version,
        region_id=region.id,
        country=profile.country,
        country_name=block.name,
        currency=block.currency,
        kyb_provider=block.kyb_provider,
        industry_id=industry.id,
        industry_confirmed=profile.confirmed and matched,
        industry_confidence=profile.industry_confidence if matched else 0.0,
        segment=segment_id,
        segment_assumed=profile.segment is None,
        required_checks=checks,
        documents=dict(block.documents),
        risk_breakdown=breakdown,
        base_risk=sum(item.points for item in breakdown),
        prohibited=industry.prohibited
        or industry.id in region.prohibited_industries
        or industry.id in block.prohibited_industries,
        restricted=industry.requires_review
        or industry.id in region.restricted_industries
        or industry.id in block.restricted_industries,
        limits=LimitsMinor(
            tier1_monthly=scale_limit(block.limits_minor.tier1_monthly, segment.limit_multiplier),
            tier2_monthly=scale_limit(block.limits_minor.tier2_monthly, segment.limit_multiplier),
        ),
        integration_preferences=industry.integration_preferences,
    )
