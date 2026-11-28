"""compose(): region x country x industry x segment composition and waitlisting."""

from __future__ import annotations

from typing import Any

import pytest

from onboardkit_policy import Bundle, Segment, Unsupported, compose, make_bundle
from onboardkit_policy.compose import scale_limit


def test_ca_smb_adds_country_segment_checks_and_uses_cad(f: Any) -> None:
    eff = f.eff(country="CA", segment=Segment.SMB, industry_id="saas_software")
    assert eff.required_checks == (
        "identity",
        "sanctions",
        "web_presence",
        "business_registration",
        "tax_id",
        "beneficial_owners",
        "business_number",
    )
    assert eff.currency == "CAD"
    assert eff.kyb_provider == "persona"
    assert eff.limits.tier1_monthly == 800_000  # 200,000 x 4
    assert [i.code for i in eff.risk_breakdown] == [
        "industry:saas_software",
        "segment:smb",
        "region:na",
        "country:ca",
    ]
    assert eff.base_risk == 12 + 5 + 0 + 2


def test_country_restricted_industry(f: Any) -> None:
    assert f.eff(country="CA", industry_id="cbd_nutraceutical").restricted
    assert f.eff(country="US", industry_id="cbd_nutraceutical").restricted  # requires_review


def test_industry_extra_checks_are_added(f: Any) -> None:
    assert "refund_policy" in f.eff(industry_id="travel_ticketing").required_checks


@pytest.mark.parametrize("industry_id", [None, "not_a_pack"])
def test_unknown_industry_falls_back_and_is_unconfirmed(f: Any, industry_id: str | None) -> None:
    eff = f.eff(industry_id=industry_id, industry_confidence=0.95)
    assert eff.industry_id == "_unknown"
    assert eff.industry_confirmed is False
    assert eff.industry_confidence == 0.0


def test_unconfirmed_profile_is_not_industry_confirmed(f: Any) -> None:
    assert f.eff(confirmed=False).industry_confirmed is False


@pytest.mark.parametrize("country", [None, "GB"])
def test_unsupported_country_is_waitlisted(f: Any, baseline: Bundle, country: str | None) -> None:
    result = compose(baseline, f.profile(country=country))
    assert isinstance(result, Unsupported)
    assert result.reason == "country_unsupported"
    assert result.template_id == "case.waitlisted"


def test_unsupported_segment_is_waitlisted(f: Any, baseline: Bundle) -> None:
    doc = baseline.to_document()
    del doc["regions"]["na"]["segment_checks"]["enterprise"]
    bundle = make_bundle(doc)
    result = compose(bundle, f.profile(segment=Segment.ENTERPRISE))
    assert isinstance(result, Unsupported)
    assert result.reason == "segment_unsupported"


@pytest.mark.parametrize(
    ("limit", "multiplier", "expected"),
    [(500_000, 1.0, 500_000), (333, 0.1, 33), (100, 1.15, 115), (999, 4.0, 3996), (7, 0.5, 3)],
)
def test_scale_limit_is_exact_and_floors(limit: int, multiplier: float, expected: int) -> None:
    # Naive float math gives floor(100 * 1.15) == 114; the exact result is 115.
    assert scale_limit(limit, multiplier) == expected
