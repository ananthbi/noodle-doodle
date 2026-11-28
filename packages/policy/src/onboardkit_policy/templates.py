"""Render merchant-facing copy from pack decision templates only (FR-1.7). Pure."""

from __future__ import annotations

from collections.abc import Mapping

from .bundle import Bundle
from .errors import PolicyError
from .models import Condition, Decision, EffectivePolicy, Money

# ISO 4217 minor-unit exponents for currencies the packs use. Unknown currencies are an error.
CURRENCY_EXPONENT: dict[str, int] = {"USD": 2, "CAD": 2, "GBP": 2, "EUR": 2}

TemplateValue = str | int


def format_money(money: Money) -> str:
    exponent = CURRENCY_EXPONENT.get(money.currency)
    if exponent is None:
        raise PolicyError(f"no minor-unit exponent for currency {money.currency}")
    major, minor = divmod(money.amount_minor, 10**exponent)
    return f"{major:,}.{minor:0{exponent}d}"


def render_template(
    bundle: Bundle, template_id: str, variables: Mapping[str, TemplateValue]
) -> str:
    template = bundle.policy.decision_templates.get(template_id)
    if template is None:
        raise PolicyError(f"unknown decision template {template_id}")
    missing = sorted(set(template.variables) - set(variables))
    if missing:
        raise PolicyError(f"template {template_id} needs variables {missing}")
    return template.text.format_map({k: variables[k] for k in template.variables})


def decision_variables(
    bundle: Bundle, eff: EffectivePolicy, decision: Decision
) -> dict[str, TemplateValue]:
    pol = bundle.policy
    variables: dict[str, TemplateValue] = {
        "currency": eff.currency,
        "country_name": eff.country_name,
        "review_sla_hours": pol.review_sla_hours,
        "appeal_sla_business_days": pol.appeal_sla_business_days,
    }
    if decision.monthly_limit is not None:
        variables["monthly_limit"] = format_money(decision.monthly_limit)
    return variables


def render_decision(bundle: Bundle, eff: EffectivePolicy, decision: Decision) -> str:
    return render_template(bundle, decision.template_id, decision_variables(bundle, eff, decision))


def render_condition(bundle: Bundle, condition: Condition) -> str:
    variables: dict[str, TemplateValue] = {}
    if condition.reserve_percent is not None:
        variables["reserve_percent"] = f"{condition.reserve_percent:g}"
    if condition.reserve_days is not None:
        variables["reserve_days"] = condition.reserve_days
    if condition.payout_hold_business_days is not None:
        variables["payout_hold_business_days"] = condition.payout_hold_business_days
    return render_template(bundle, condition.template_id, variables)
