"""Template-only copy (FR-1.7). No model ever writes merchant-facing decision or status text.

- Decision copy comes from the pack's ``policy.decision_templates`` (``render_decision_copy``).
- Assistant status messages come from the fixed ``AGENT_COPY`` table below.

Rendering accepts only the variables a template declares, rejects attribute/index access and format
specs in placeholders, and formats money from integer minor units.
"""

from __future__ import annotations

import string
from collections.abc import Mapping
from dataclasses import dataclass

from onboardkit_agents.knowledge import TemplateInfo
from onboardkit_policy.models import Money


class TemplateError(ValueError):
    pass


_MINOR_DIGITS = {"JPY": 0, "KRW": 0}


def format_money(m: Money) -> str:
    digits = _MINOR_DIGITS.get(m.currency, 2)
    major = m.amount_minor / (10**digits) if digits else m.amount_minor
    return f"{major:,.{digits}f} {m.currency}"


TemplateValue = str | int | float | Money


def render(text: str, declared: tuple[str, ...], variables: Mapping[str, TemplateValue]) -> str:
    fields: list[str] = []
    for _, name, spec, conv in string.Formatter().parse(text):
        if name is None:
            continue
        if not name.isidentifier() or spec or conv:
            raise TemplateError("placeholders must be bare variable names")
        if name not in declared:
            raise TemplateError(f"template uses undeclared variable {name!r}")
        fields.append(name)
    missing = [f for f in fields if f not in variables]
    if missing:
        raise TemplateError(f"missing template variables {sorted(set(missing))}")
    values = {
        k: format_money(v) if isinstance(v, Money) else str(v)
        for k, v in variables.items()
        if k in fields
    }
    return text.format_map(values)


def render_decision_copy(
    template_id: str, templates: Mapping[str, TemplateInfo], variables: Mapping[str, TemplateValue]
) -> str:
    tpl = templates.get(template_id)
    if tpl is None:
        raise TemplateError(f"unknown template {template_id!r}")
    return render(tpl.text, tpl.variables, variables)


@dataclass(frozen=True, slots=True)
class AgentCopy:
    template_id: str
    text: str
    variables: tuple[str, ...] = ()


AGENT_COPY: dict[str, AgentCopy] = {
    c.template_id: c
    for c in (
        AgentCopy(
            "agent.draft_ready",
            "Thanks! Here's what I understood about your business. Please check it, "
            "edit anything that's wrong, and confirm.",
        ),
        AgentCopy(
            "agent.draft_needs_detail",
            "Thanks! I couldn't tell everything about your business yet. Please fill in "
            "the missing details below, or tell me more, then confirm.",
        ),
        AgentCopy(
            "agent.country_needed",
            "Thanks! Which country is your business based in? Tell me here or pick it below. "
            "We currently support businesses in the United States and Canada.",
        ),
        AgentCopy(
            "agent.checks_started", "Thanks for confirming. I'm running a few quick checks now."
        ),
        AgentCopy(
            "agent.identity_action",
            "Please verify your identity with our partner using the secure link. It usually takes "
            "a couple of minutes.",
        ),
        AgentCopy(
            "agent.business_action",
            "Please verify your business with our partner using the secure link. It usually "
            "takes a few minutes.",
        ),
        AgentCopy(
            "agent.payment_link_ready",
            "You're approved to start. Make a small test payment with the sandbox link to go live.",
        ),
        AgentCopy("agent.live", "Your test payment arrived. You're live!"),
        AgentCopy(
            "agent.in_review",
            "A member of our team will review your application. We'll let you know as soon "
            "as it's done.",
        ),
    )
}


def agent_copy(template_id: str, variables: Mapping[str, TemplateValue] | None = None) -> str:
    c = AGENT_COPY.get(template_id)
    if c is None:
        raise TemplateError(f"unknown agent copy {template_id!r}")
    return render(c.text, c.variables, variables or {})
