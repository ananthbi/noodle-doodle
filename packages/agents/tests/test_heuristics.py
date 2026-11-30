"""Offline intake heuristics: fixes found by the ADR-0015 golden and red-team sets."""

from __future__ import annotations

import time

import pytest

from onboardkit_agents.geo import country_from_location
from onboardkit_agents.heuristics import extract_profile, find_urls, kw_hits
from onboardkit_agents.knowledge import IntakeKnowledge


@pytest.mark.parametrize(
    ("text", "keywords", "hits"),
    [
        ("a publicly traded cruise line", ["cruises"], 1),
        ("an enterprise supplement brand", ["supplements"], 1),
        ("ebooks on gardening", ["ebook"], 1),
        ("tours and a tour", ["tour", "tours"], 1),  # singular and plural count once
        ("a saas startup", ["saas"], 1),
        ("apparel", ["app"], 0),  # still whole words only
    ],
)
def test_keyword_plurals(text: str, keywords: list[str], hits: int) -> None:
    assert kw_hits(text, keywords) == hits


def test_tie_goes_to_the_more_restrictive_industry(knowledge: IntakeKnowledge) -> None:
    # One weapons keyword, one travel keyword: a tie at confidence 0.5. Proposing the prohibited
    # reading lets the engine route it to T3 (prohibited_industry_unconfirmed), never Decline.
    x = extract_profile("We sell rifles and also run guided hunting tours.", [], knowledge)
    assert (x.industry_id, x.industry_confidence) == ("weapons", 0.5)


@pytest.mark.parametrize(
    ("text", "country"),
    [
        ("Handmade jewelry studio in Tbilisi, Georgia.", None),  # the country, not the state
        ("Paid newsletter, Atlanta, GA.", "US"),  # the state through its code
        ("We ship across Latin America from Bogota.", None),
        ("Bus tours across North America.", None),
        ("Candles from Austin, Texas.", "US"),
    ],
)
def test_country_names_that_collide(knowledge: IntakeKnowledge, text: str, country: str) -> None:
    assert extract_profile(text, [], knowledge).country == country


def test_georgia_alone_is_not_a_us_state() -> None:
    assert country_from_location("Tbilisi, Georgia") is None
    assert country_from_location("Savannah, GA 31401") == "US"


def test_find_urls_is_linear_on_long_tokens() -> None:
    # Regression: a 100k-character token made the bare-domain regex quadratic (~20 s of CPU).
    started = time.perf_counter()
    assert find_urls("A" * 100_000) == []
    assert time.perf_counter() - started < 1.0


def test_find_urls_still_finds_subdomains_and_paths() -> None:
    text = "see shop.rosastacos.com and instagram.com/maya, email me@example.com"
    assert find_urls(text) == ["rosastacos.com", "instagram.com/maya", "example.com"]
