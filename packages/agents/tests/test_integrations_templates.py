from __future__ import annotations

import pytest

from onboardkit_agents.integrations import EmptyCatalogError, rank_integrations
from onboardkit_agents.knowledge import IntakeKnowledge, TemplateInfo
from onboardkit_agents.models import ProfileDraft
from onboardkit_agents.templates import (
    AGENT_COPY,
    TemplateError,
    agent_copy,
    render,
    render_decision_copy,
)
from onboardkit_policy.models import Money, Segment


def test_j1_ranks_payment_link_first(knowledge: IntakeKnowledge) -> None:
    profile = ProfileDraft(
        industry_id="retail_goods",
        segment=Segment.SOLE_PROP,
        country="US",
        channels=("social", "in_person"),
    )
    prefs = knowledge.industries["retail_goods"].integration_preferences
    rec = rank_integrations(profile, knowledge.catalog, prefs)
    assert rec.primary.id == "payment_link"
    assert len(rec.alternatives) == 2
    assert "server_api" not in {o.id for o in rec.alternatives}


def test_saas_smb_prefers_engineering_paths(knowledge: IntakeKnowledge) -> None:
    profile = ProfileDraft(
        industry_id="saas_software", segment=Segment.SMB, channels=("api", "website")
    )
    prefs = knowledge.industries["saas_software"].integration_preferences
    rec = rank_integrations(profile, knowledge.catalog, prefs)
    assert rec.primary.id in {"server_api", "hosted_checkout"}


def test_ranking_is_deterministic(knowledge: IntakeKnowledge) -> None:
    profile = ProfileDraft(channels=("social",), segment=None)
    a = rank_integrations(profile, knowledge.catalog)
    b = rank_integrations(profile, knowledge.catalog)
    assert a == b


def test_empty_catalog() -> None:
    with pytest.raises(EmptyCatalogError):
        rank_integrations(ProfileDraft(), [])


def test_decision_copy_from_pack_templates(knowledge: IntakeKnowledge) -> None:
    tpl = knowledge.templates["decision.t1_approved"]
    variables: dict[str, str | int | float | Money] = {
        "monthly_limit": Money(amount_minor=500000, currency="USD"),
        "currency": "USD",
        "country_name": "United States",
        "review_sla_hours": 24,
        "appeal_sla_business_days": 5,
    }
    text = render_decision_copy("decision.t1_approved", knowledge.templates, variables)
    assert "{" not in text
    if "monthly_limit" in tpl.variables:
        assert "5,000.00 USD" in text


def test_every_pack_template_renders(knowledge: IntakeKnowledge) -> None:
    values: dict[str, str | int | float | Money] = {
        "monthly_limit": Money(amount_minor=250000, currency="USD"),
        "currency": "USD",
        "review_sla_hours": 24,
        "appeal_sla_business_days": 5,
        "reserve_percent": 10,
        "reserve_days": 90,
        "payout_hold_business_days": 3,
        "country_name": "United States",
    }
    for tid in knowledge.templates:
        assert render_decision_copy(tid, knowledge.templates, values)


@pytest.mark.parametrize(
    "text",
    ["Hi {name}", "Limit {monthly_limit.__class__}", "Limit {monthly_limit!r}", "{currency:>10}"],
)
def test_template_rejects_unsafe_placeholders(text: str) -> None:
    with pytest.raises(TemplateError):
        render(text, ("monthly_limit", "currency"), {"monthly_limit": 1, "currency": "USD"})


def test_template_missing_variable() -> None:
    templates = {"x": TemplateInfo("Up to {monthly_limit}", ("monthly_limit",))}
    with pytest.raises(TemplateError):
        render_decision_copy("x", templates, {})
    with pytest.raises(TemplateError):
        render_decision_copy("nope", templates, {})


def test_agent_copy_is_static() -> None:
    for tid in AGENT_COPY:
        assert agent_copy(tid)
    with pytest.raises(TemplateError):
        agent_copy("agent.free_text")


def test_business_action_copy_is_plain_language() -> None:
    text = agent_copy("agent.business_action")
    assert "verify your business" in text
    assert "secure link" in text
    assert "{" not in text
    assert "http" not in text
