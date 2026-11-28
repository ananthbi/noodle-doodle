from __future__ import annotations

import json
from pathlib import Path

import pytest

from onboardkit_agents.knowledge import IntakeKnowledge
from onboardkit_agents.models import FencedContent
from onboardkit_agents.untrusted import fence_untrusted
from onboardkit_policy.bundle import Bundle
from onboardkit_policy.loader import load_bundle

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="session")
def bundle() -> Bundle:
    return load_bundle(REPO / "packs")


@pytest.fixture(scope="session")
def knowledge(bundle: Bundle) -> IntakeKnowledge:
    return IntakeKnowledge.from_bundle(bundle)


@pytest.fixture(scope="session")
def sites() -> dict[str, str]:
    data: dict[str, str] = json.loads(
        (REPO / "reference-prototype" / "fixtures" / "sites.json").read_text("utf-8")
    )
    return data


@pytest.fixture
def page(sites: dict[str, str]):  # type: ignore[no-untyped-def]
    def _page(key: str) -> FencedContent:
        return fence_untrusted(sites[key], key)

    return _page
