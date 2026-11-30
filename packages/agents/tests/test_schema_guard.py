"""ADR-0001 structural guarantee: no LLM-fillable schema has a decision/tier/score/limit field."""

from __future__ import annotations

import re
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from onboardkit_agents.models import (
    IntegrationRecommendation,
    LLMMessage,
    ProfileDraft,
    ProfileExtraction,
)
from onboardkit_agents.summary import ReviewerSummary, SummaryDraft

FORBIDDEN = re.compile(
    r"(decision|decide|tier|score|risk|limit|approv|declin|reject|verdict|outcome|reserve|"
    r"payout|sanction|allow|block|policy)",
    re.IGNORECASE,
)
LLM_SCHEMAS: list[type[BaseModel]] = [
    ProfileExtraction,
    ProfileDraft,
    IntegrationRecommendation,
    # Reviewer copilot (M2): the model fills SummaryDraft; ReviewerSummary is what is served.
    SummaryDraft,
    ReviewerSummary,
]


def _property_names(node: Any) -> set[str]:
    names: set[str] = set()
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            names |= set(props)
        for v in node.values():
            names |= _property_names(v)
    elif isinstance(node, list):
        for v in node:
            names |= _property_names(v)
    return names


@pytest.mark.parametrize("model", LLM_SCHEMAS, ids=lambda m: m.__name__)
def test_no_decision_fields(model: type[BaseModel]) -> None:
    names = _property_names(model.model_json_schema())
    assert names, "schema walk found no properties"
    bad = sorted(n for n in names if FORBIDDEN.search(n))
    assert bad == [], f"{model.__name__} exposes decision-like fields: {bad}"


@pytest.mark.parametrize("extra", ["tier", "risk_score", "approved", "monthly_limit", "decision"])
def test_extraction_rejects_smuggled_decision_fields(extra: str) -> None:
    payload = {"industry_id": "retail_goods", "industry_confidence": 0.9, extra: "T1_AUTO_APPROVE"}
    with pytest.raises(ValidationError):
        ProfileExtraction.model_validate(payload)


def test_message_schema_has_no_tools() -> None:
    # The only "tool" a model sees is the output schema; messages cannot carry tool definitions.
    assert not any("tool" in n for n in _property_names(LLMMessage.model_json_schema()))
