"""J1 golden case: a US sole-prop candle maker (fixture instagram.com/mayaslowburn) with every check
passing is auto-approved on the default tenant's bundle."""

from __future__ import annotations

from pathlib import Path

from onboardkit_policy import (
    CheckResult,
    EffectivePolicy,
    MerchantProfile,
    Money,
    Segment,
    Tier,
    compose,
    decide,
    load_bundle,
    render_decision,
)


def test_j1_us_sole_prop_candle_maker_all_checks_pass_is_t1(
    packs_dir: Path, tenants_dir: Path
) -> None:
    bundle = load_bundle(packs_dir, tenants_dir / "ten_default")
    assert bundle.tenant_id == "ten_default"
    profile = MerchantProfile(
        business_name="Synthetic Slow Burn Candles",
        description="Hand-poured soy candles sold at a weekend market and via social DMs.",
        industry_id="retail_goods",
        industry_confidence=0.92,
        segment=Segment.SOLE_PROP,
        country="US",
        channels=("social", "in_person"),
        web_url="https://instagram.com/mayaslowburn",
        expected_monthly_volume=Money(amount_minor=150_000, currency="USD"),
        confirmed=True,
    )
    eff = compose(bundle, profile)
    assert isinstance(eff, EffectivePolicy)
    assert eff.required_checks == ("identity", "sanctions", "web_presence", "tax_id")
    assert eff.kyb_provider == "middesk"
    assert eff.base_risk == 20

    checks = [
        CheckResult(check="identity", status="pass", provider="mock"),
        CheckResult(
            check="sanctions",
            status="pass",
            provider="mock",
            match_score=0.0,
            secondary_attribute_match=False,
        ),
        CheckResult(check="web_presence", status="pass", provider="fetcher"),
        CheckResult(check="tax_id", status="pass", provider="mock"),
    ]
    decision = decide(bundle, eff, checks, [])

    assert decision.tier is Tier.T1_AUTO_APPROVE
    assert decision.legal_prohibition is False
    assert decision.monthly_limit == Money(amount_minor=500_000, currency="USD")
    assert decision.conditions == ()
    assert decision.template_id == "decision.t1_approved"
    assert decision.reason_codes == ("threshold:t1",)
    assert decision.bundle_hash == bundle.hash
    assert decision.bundle_version == bundle.version
    assert "5,000.00 USD" in render_decision(bundle, eff, decision)


def test_default_tenant_overlay_is_empty_so_hash_matches_baseline(
    packs_dir: Path, tenants_dir: Path
) -> None:
    base = load_bundle(packs_dir)
    tenant = load_bundle(packs_dir, tenants_dir / "ten_default")
    assert tenant.hash == base.hash
    assert tenant.version == base.version
