"""Decision copy comes only from pack templates (FR-1.7)."""

from __future__ import annotations

from typing import Any

import pytest

from onboardkit_policy import (
    Bundle,
    Condition,
    Money,
    PolicyError,
    decide,
    render_condition,
    render_decision,
    render_template,
)
from onboardkit_policy.templates import format_money


@pytest.mark.parametrize(
    ("money", "text"),
    [
        (Money(amount_minor=500_000, currency="USD"), "5,000.00"),
        (Money(amount_minor=5, currency="CAD"), "0.05"),
        (Money(amount_minor=123_456_789, currency="EUR"), "1,234,567.89"),
    ],
)
def test_format_money(money: Money, text: str) -> None:
    assert format_money(money) == text


def test_format_money_rejects_unknown_currency() -> None:
    with pytest.raises(PolicyError, match="exponent"):
        format_money(Money(amount_minor=1, currency="JPY"))


def test_render_review_and_decline(f: Any, baseline: Bundle) -> None:
    eff = f.eff()
    review = decide(baseline, eff, [], [])
    assert "24 hours" in render_decision(baseline, eff, review)
    weapons = f.eff(industry_id="weapons")
    decline = decide(baseline, weapons, f.passing(weapons), [])
    assert "5 business days" in render_decision(baseline, weapons, decline)


def test_render_conditions(baseline: Bundle) -> None:
    reserve, hold = baseline.policy.tier2_conditions
    assert render_condition(baseline, reserve).startswith("10% of each payment")
    assert "3 business days" in render_condition(baseline, hold)
    after = baseline.policy.post_review_conditions[0]
    assert "manual review" in render_condition(baseline, after)


def test_render_template_errors(baseline: Bundle) -> None:
    with pytest.raises(PolicyError, match="unknown decision template"):
        render_template(baseline, "decision.nope", {})
    with pytest.raises(PolicyError, match="needs variables"):
        render_template(baseline, "decision.t1_approved", {"currency": "USD"})
    bad = Condition(code="rolling_reserve", template_id="condition.rolling_reserve")
    with pytest.raises(PolicyError, match="needs variables"):
        render_condition(baseline, bad)
