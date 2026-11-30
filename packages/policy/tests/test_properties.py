"""Hypothesis properties from ADR-0001/0002.

Two orderings are used:
- tier order (T1 < T2 < T3 < DECLINE): strict, for risk inputs that are monotone by design;
- approval order (T1 > T2 > not approved): "more permissive" means closer to transacting. Some
  risk inputs (lower confidence, a vendor error) deliberately turn an automated decline into a human
  review (ADR-0001 fail closed), which is stricter in approval order but lower in tier order.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from onboardkit_policy import (
    Bundle,
    CheckResult,
    Decision,
    EffectivePolicy,
    GuardrailError,
    IndustryCode,
    MerchantProfile,
    PackValidationError,
    Segment,
    Signal,
    TenantOverlay,
    Tier,
    Unsupported,
    apply_overlay,
    compose,
    decide,
    industries_for_code,
    make_bundle,
)

SETTINGS = settings(
    max_examples=500, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
INDUSTRIES = [
    "_unknown",
    "cbd_nutraceutical",
    "digital_creator",
    "food_beverage",
    "professional_services",
    "retail_goods",
    "saas_software",
    "travel_ticketing",
    "weapons",
    None,
]
SIGNALS = [
    "no_web_presence",
    "industry_low_confidence",
    "high_volume_new_merchant",
    "kyb_name_mismatch",
    "prompt_injection_suspected",
    "unlisted_signal",
]
CHECKS = [
    "identity",
    "sanctions",
    "web_presence",
    "tax_id",
    "business_registration",
    "beneficial_owners",
    "financial_statements",
    "business_number",
    "product_lab_certificates",
    "refund_policy",
    "address",
]
# Non-error statuses in increasing severity (error is handled separately: it disables the score).
SEVERITY = ["pass", "warn", "review", "needs_document", "fail"]


def approval_rank(outcome: Decision | Unsupported) -> tuple[int, int]:
    """Higher = more permissive: (approval level, monthly limit)."""
    if isinstance(outcome, Unsupported) or outcome.monthly_limit is None:
        return (0, 0)
    level = 2 if outcome.tier is Tier.T1_AUTO_APPROVE else 1
    return (level, outcome.monthly_limit.amount_minor)


profiles = st.builds(
    MerchantProfile,
    industry_id=st.sampled_from(INDUSTRIES),
    industry_confidence=st.floats(0, 1),
    segment=st.sampled_from([*Segment, None]),
    country=st.sampled_from(["US", "CA", "GB", None]),
    confirmed=st.booleans(),
)


@dataclass(frozen=True)
class CheckState:
    severity: int  # index into SEVERITY
    error: bool
    score: float | None
    secondary: bool


check_states = st.builds(
    CheckState,
    severity=st.integers(0, len(SEVERITY) - 1),
    error=st.booleans(),
    score=st.none() | st.floats(0, 1),
    secondary=st.booleans(),
)


@dataclass(frozen=True)
class Inputs:
    states: dict[str, CheckState]
    signals: frozenset[str]

    def checks(self) -> list[CheckResult]:
        out = []
        for name, s in sorted(self.states.items()):
            sanctions = name == "sanctions"
            out.append(
                CheckResult(
                    check=name,
                    status="error" if s.error else SEVERITY[s.severity],  # type: ignore[arg-type]
                    match_score=s.score if sanctions and not s.error else None,
                    secondary_attribute_match=s.secondary if sanctions else None,
                )
            )
        return out

    def signal_list(self) -> list[Signal]:
        return [Signal(code=c) for c in sorted(self.signals)]


inputs = st.builds(
    Inputs,
    states=st.dictionaries(st.sampled_from(CHECKS), check_states),
    signals=st.frozensets(st.sampled_from(SIGNALS)),
)


# Clean merchants (every check passes, only weighted signals) are where loosening shows up; purely
# random inputs almost always fail closed to T3 and would make the properties vacuous.
def _clean(deviant: dict[str, CheckState], sigs: frozenset[str]) -> Inputs:
    states = {c: CheckState(0, False, 0.0, False) for c in CHECKS}
    states.update(deviant)
    return Inputs(states=states, signals=sigs)


clean_inputs = st.builds(
    _clean,
    st.dictionaries(st.sampled_from(CHECKS), check_states, max_size=1),
    st.frozensets(st.sampled_from(SIGNALS[:5])),
)
any_inputs = st.one_of(clean_inputs, inputs)
supported_profiles = st.builds(
    MerchantProfile,
    industry_id=st.sampled_from(INDUSTRIES),
    industry_confidence=st.floats(0, 1),
    segment=st.sampled_from(list(Segment)),
    country=st.sampled_from(["US", "CA"]),
    confirmed=st.booleans(),
)
any_profiles = st.one_of(supported_profiles, profiles)


@st.composite
def escalated(draw: st.DrawFn, base: Inputs, allow_error: bool) -> Inputs:
    """Same or more risk on every dimension. Results are never removed (missing is its own rule)."""
    states = dict(base.states)
    for name, s in base.states.items():
        states[name] = CheckState(
            severity=draw(st.integers(s.severity, len(SEVERITY) - 1)),
            error=s.error or (allow_error and draw(st.booleans())),
            score=None if s.score is None else draw(st.floats(s.score, 1)),
            secondary=s.secondary or draw(st.booleans()),
        )
    extra = draw(st.frozensets(st.sampled_from(SIGNALS)))
    return Inputs(states=states, signals=base.signals | extra)


def outcome(bundle: Bundle, profile: MerchantProfile, i: Inputs) -> Decision | Unsupported:
    eff = compose(bundle, profile)
    if isinstance(eff, Unsupported):
        return eff
    return decide(bundle, eff, i.checks(), i.signal_list())


@SETTINGS
@given(profile=any_profiles, data=st.data(), base=any_inputs)
def test_more_risk_never_lowers_the_tier(
    baseline: Bundle, profile: MerchantProfile, data: st.DataObject, base: Inputs
) -> None:
    eff = compose(baseline, profile)
    assume(isinstance(eff, EffectivePolicy))
    assert isinstance(eff, EffectivePolicy)
    worse = data.draw(escalated(base, allow_error=False))
    before = decide(baseline, eff, base.checks(), base.signal_list())
    after = decide(baseline, eff, worse.checks(), worse.signal_list())
    assert after.tier.restrictiveness >= before.tier.restrictiveness
    assert approval_rank(after) <= approval_rank(before)


@SETTINGS
@given(profile=any_profiles, data=st.data(), base=any_inputs)
def test_more_risk_never_moves_toward_approval(
    baseline: Bundle, profile: MerchantProfile, data: st.DataObject, base: Inputs
) -> None:
    worse = data.draw(escalated(base, allow_error=True))
    lower_conf = profile.model_copy(
        update={"industry_confidence": data.draw(st.floats(0, profile.industry_confidence))}
    )
    assert approval_rank(outcome(baseline, lower_conf, worse)) <= approval_rank(
        outcome(baseline, profile, base)
    )


restricted_profiles = st.builds(
    MerchantProfile,
    industry_id=st.sampled_from(["cbd_nutraceutical", "weapons"]),
    industry_confidence=st.floats(0, 1),
    segment=st.sampled_from([*Segment, None]),
    country=st.sampled_from(["US", "CA"]),
    confirmed=st.booleans(),
)


@SETTINGS
@given(profile=restricted_profiles, i=any_inputs)
def test_restricted_or_prohibited_never_approves(
    baseline: Bundle, profile: MerchantProfile, i: Inputs
) -> None:
    eff = compose(baseline, profile)
    assert isinstance(eff, EffectivePolicy)
    assert eff.restricted or eff.prohibited
    d = outcome(baseline, profile, i)
    assert isinstance(d, Decision)
    assert d.tier in (Tier.T3_REVIEW, Tier.DECLINE)
    assert d.monthly_limit is None


@SETTINGS
@given(profile=any_profiles, i=any_inputs)
def test_automation_declines_only_on_legal_prohibition(
    baseline: Bundle, profile: MerchantProfile, i: Inputs
) -> None:
    d = outcome(baseline, profile, i)
    if isinstance(d, Decision) and d.tier is Tier.DECLINE:
        assert d.legal_prohibition
        assert {"sanctions_strong_match", "prohibited_industry"} & set(d.reason_codes)
    if isinstance(d, Decision) and d.legal_prohibition:
        assert d.tier is Tier.DECLINE


@SETTINGS
@given(profile=any_profiles, i=any_inputs, data=st.data())
def test_replay_with_pinned_bundle_is_deterministic(
    baseline: Bundle, profile: MerchantProfile, i: Inputs, data: st.DataObject
) -> None:
    pinned = make_bundle(json.loads(baseline.canonical_json()))
    assert pinned.hash == baseline.hash
    first = outcome(baseline, profile, i)
    checks = data.draw(st.permutations(i.checks()))
    signals = data.draw(st.permutations(i.signal_list()))
    eff = compose(pinned, profile)
    replay = eff if isinstance(eff, Unsupported) else decide(pinned, eff, checks, signals)
    assert replay == first


# ------------------------------------------------------------------ overlays


def _knob(path: tuple[str, ...], value: Any) -> dict[str, Any]:
    node: dict[str, Any] = {path[-1]: value}
    for key in reversed(path[:-1]):
        node = {key: node}
    return node


def _merge(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    out = dict(a)
    for k, v in b.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


# The overlay property draws knobs and merchants from the same small universe so that a knob
# actually touches the merchant often enough to expose a missed loosening (mutation-tested).
FOCUS_INDUSTRIES = ["retail_goods", "cbd_nutraceutical", "weapons", "travel_ticketing"]
FOCUS_CHECKS = [
    "identity",
    "sanctions",
    "web_presence",
    "tax_id",
    "refund_policy",
    "business_number",
]
_pid = st.sampled_from(FOCUS_INDUSTRIES)
uncorroborated_profiles = st.builds(
    MerchantProfile,
    industry_id=st.just("food_beverage"),
    industry_confidence=st.floats(0, 1, exclude_max=True),
    segment=st.sampled_from([*Segment, None]),
    country=st.sampled_from(["US", "CA"]),
    confirmed=st.booleans(),
)


@SETTINGS
@given(profile=uncorroborated_profiles, i=any_inputs)
def test_uncorroborated_near_restricted_industry_never_approves(
    baseline: Bundle, profile: MerchantProfile, i: Inputs
) -> None:
    """T-L3: an AI-proposed (confidence < 1.0) near-restricted industry is never auto-approved."""
    assert "food_beverage" in baseline.policy.corroboration_required_industries
    d = outcome(baseline, profile, i)
    assert isinstance(d, Decision)
    assert d.tier in (Tier.T3_REVIEW, Tier.DECLINE)
    assert d.monthly_limit is None


_seg = st.sampled_from([s.value for s in Segment])
_cc = st.sampled_from(["US", "CA"])
_check = st.sampled_from(FOCUS_CHECKS)
focused_profiles = st.builds(
    MerchantProfile,
    industry_id=_pid,
    industry_confidence=st.floats(0, 1),
    segment=st.sampled_from(list(Segment)),
    country=_cc,
    confirmed=st.booleans(),
)
focused_inputs = st.builds(
    _clean,
    st.dictionaries(_check, check_states, max_size=1),
    st.frozensets(st.sampled_from(SIGNALS[:5])),
)
_sig = st.sampled_from(SIGNALS[:5])
_risk = st.integers(0, 120)


def _list_knob(
    path: tuple[str, ...], item: st.SearchStrategy[str]
) -> st.SearchStrategy[dict[str, Any]]:
    return st.builds(lambda op, x: _knob(path, {op: [x]}), st.sampled_from(["add", "remove"]), item)


knobs = st.one_of(
    st.builds(lambda v: _knob(("policy", "thresholds", "auto_approve_max"), v), _risk),
    st.builds(lambda v: _knob(("policy", "thresholds", "conditional_max"), v), _risk),
    st.builds(lambda s, v: _knob(("policy", "signal_weights", s), v), _sig, _risk),
    _list_knob(("policy", "force_review_signals"), _sig),
    _list_knob(("policy", "corroboration_required_industries"), _pid),
    st.builds(lambda v: _knob(("policy", "industry_low_confidence_below"), v), st.floats(0, 1)),
    st.builds(lambda v: _knob(("policy", "sanctions", "review_min_score"), v), st.floats(0, 0.94)),
    st.builds(
        lambda v: _knob(("policy", "sanctions", "auto_decline_min_score"), v), st.floats(0.71, 1)
    ),
    _list_knob(("regions", "na", "base_checks"), _check),
    st.builds(
        lambda s, op, c: _knob(("regions", "na", "segment_checks", s), {op: [c]}),
        _seg,
        st.sampled_from(["add", "remove"]),
        _check,
    ),
    _list_knob(("regions", "na", "prohibited_industries"), _pid),
    _list_knob(("regions", "na", "restricted_industries"), _pid),
    st.builds(lambda v: _knob(("regions", "na", "risk"), v), _risk),
    st.builds(lambda c, v: _knob(("regions", "na", "countries", c, "risk"), v), _cc, _risk),
    st.builds(
        lambda c, t, v: _knob(("regions", "na", "countries", c, "limits_minor", t), v),
        _cc,
        st.sampled_from(["tier1_monthly", "tier2_monthly"]),
        st.integers(0, 2_000_000),
    ),
    st.builds(
        lambda c, op, x: _knob(("regions", "na", "countries", c, "extra_checks"), {op: [x]}),
        _cc,
        st.sampled_from(["add", "remove"]),
        _check,
    ),
    st.builds(
        lambda c, op, x: _knob(
            ("regions", "na", "countries", c, "prohibited_industries"), {op: [x]}
        ),
        _cc,
        st.sampled_from(["add", "remove"]),
        _pid,
    ),
    st.builds(lambda p, v: _knob(("industries", p, "base_risk"), v), _pid, _risk),
    st.builds(lambda p, v: _knob(("industries", p, "prohibited"), v), _pid, st.booleans()),
    st.builds(lambda p, v: _knob(("industries", p, "requires_review"), v), _pid, st.booleans()),
    st.builds(lambda s, v: _knob(("segments", s, "risk"), v), _seg, _risk),
    st.builds(lambda s, v: _knob(("segments", s, "limit_multiplier"), v), _seg, st.floats(0.1, 30)),
)


@settings(SETTINGS, max_examples=2000)
@given(
    knob_list=st.lists(knobs, min_size=1, max_size=3),
    profile=st.one_of(focused_profiles, any_profiles),
    i=st.one_of(focused_inputs, any_inputs),
)
def test_overlay_without_approval_is_never_more_permissive(
    baseline: Bundle, knob_list: list[dict[str, Any]], profile: MerchantProfile, i: Inputs
) -> None:
    overrides: dict[str, Any] = {}
    for knob in knob_list:
        overrides = _merge(overrides, knob)
    overlay = TenantOverlay(tenant_id="ten_prop", overrides=overrides)
    try:
        tenant = apply_overlay(baseline, overlay)
    except (GuardrailError, PackValidationError):
        tenant = None
    assume(tenant is not None)
    assert tenant is not None
    assert approval_rank(outcome(tenant, profile, i)) <= approval_rank(
        outcome(baseline, profile, i)
    )


def test_platform_approved_overlay_can_loosen(baseline: Bundle) -> None:
    """Counter-check: the guardrail is what keeps the property above true."""
    overrides = {"policy": {"thresholds": {"auto_approve_max": 50}}}
    approved = TenantOverlay.model_validate(
        {
            "tenant_id": "ten_prop",
            "platform_approved": True,
            "approval": {
                "approved_by": "idp|approver",
                "approved_at": "2026-11-27T00:00:00Z",
                "reference": "https://example.invalid/pr/2",
            },
            "overrides": overrides,
        }
    )
    tenant = apply_overlay(baseline, approved)
    profile = MerchantProfile(
        industry_id="retail_goods",
        industry_confidence=0.9,
        segment=Segment.SOLE_PROP,
        country="US",
        confirmed=True,
    )
    i = Inputs(
        states={
            c: CheckState(0, False, 0.0, False)
            for c in ("identity", "sanctions", "web_presence", "tax_id")
        },
        signals=frozenset({"no_web_presence"}),
    )
    assert approval_rank(outcome(tenant, profile, i)) > approval_rank(outcome(baseline, profile, i))


# ---------------------------------------------------------------- M2: vendor industry codes
_naics = st.sampled_from(["722511", "311811", "325411", "456191", "513210", "561520", "111110"])
_kyb_status = st.sampled_from(["pass", "warn", "review", "needs_document", "fail", "error"])


@SETTINGS
@given(profile=any_profiles, i=any_inputs, code=_naics, status=_kyb_status)
def test_vendor_industry_code_only_helps_when_it_matches_the_confirmed_industry(
    baseline: Bundle, profile: MerchantProfile, i: Inputs, code: str, status: str
) -> None:
    """ADR-0001 corroboration: adding a KYB industry code is more permissive only when the KYB
    check passed and the code maps to exactly the confirmed industry; otherwise it never helps."""
    eff = compose(baseline, profile)
    if isinstance(eff, Unsupported):
        return
    without = decide(baseline, eff, i.checks(), i.signal_list())
    vendor = CheckResult(
        check="kyb_industry",
        status=status,  # type: ignore[arg-type]
        industry_code=IndustryCode(scheme="naics", code=code),
    )
    with_code = decide(baseline, eff, [*i.checks(), vendor], i.signal_list())
    if approval_rank(with_code) > approval_rank(without):
        assert status == "pass"
        assert industries_for_code(baseline.industries, vendor.industry_code) == (  # type: ignore[arg-type]
            eff.industry_id,
        )
        assert eff.industry_id in baseline.policy.corroboration_required_industries
