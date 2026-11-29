"""Bundles: canonical hashing, round trips and cross-field validation."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from typing import Any

import pytest

from onboardkit_policy import Bundle, PackValidationError, make_bundle

Doc = dict[str, Any]


def test_version_and_hash_format(baseline: Bundle) -> None:
    assert re.fullmatch(r"[0-9a-f]{64}", baseline.hash)
    assert re.fullmatch(r"1\.0\.0\+[0-9a-f]{12}", baseline.version)
    assert baseline.version.endswith(baseline.hash[:12])
    assert baseline.tenant_id is None


def test_round_trip_through_canonical_json_is_identical(baseline: Bundle) -> None:
    again = make_bundle(json.loads(baseline.canonical_json()))
    assert again.hash == baseline.hash
    assert again.document == baseline.document


def test_hash_ignores_key_order_but_not_content(baseline: Bundle) -> None:
    doc = baseline.to_document()
    reordered = {k: doc[k] for k in reversed(list(doc))}
    assert make_bundle(reordered).hash == baseline.hash
    doc["policy"]["review_sla_hours"] = 48
    assert make_bundle(doc).hash != baseline.hash


def test_accessors(baseline: Bundle) -> None:
    assert set(baseline.regions) == {"na"}
    assert "_unknown" in baseline.industries
    assert set(baseline.segments) == {"sole_prop", "smb", "enterprise"}
    assert baseline.integrations[0].id == "payment_link"
    assert baseline.find_country("CA") is not None
    assert baseline.find_country("MX") is None


def _walk(doc: Doc, keys: list[str]) -> Any:
    node: Any = doc
    for key in keys:
        node = node[int(key)] if isinstance(node, list) else node[key]
    return node


def _set(path: str, value: Any) -> Callable[[Doc], None]:
    def mutate(doc: Doc) -> None:
        *parents, last = path.split("/")
        node = _walk(doc, parents)
        node[last] = value

    return mutate


def _drop(path: str) -> Callable[[Doc], None]:
    def mutate(doc: Doc) -> None:
        *parents, last = path.split("/")
        node = _walk(doc, parents)
        del node[last]

    return mutate


def _dup_country(doc: Doc) -> None:
    other = copy.deepcopy(doc["regions"]["na"])
    other["id"] = "zz"
    other["countries"] = {"US": other["countries"]["US"]}
    doc["regions"]["zz"] = other


def _dup_integration(doc: Doc) -> None:
    doc["integrations"].append(copy.deepcopy(doc["integrations"][0]))


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (_set("policy/thresholds/auto_approve_max", 60), "auto_approve_max must be <="),
        (_set("policy/sanctions/review_min_score", 0.95), "review_min_score must be <"),
        (_set("policy/force_review_signals", ["unweighted_signal"]), "without a weight"),
        (_drop("policy/decision_templates/decision.t1_approved"), "is missing"),
        (_set("policy/decision_templates/case.waitlisted/outcome", "approved"), "outcome must be"),
        (_set("policy/tier2_conditions/0/template_id", "condition.nope"), "unknown template_id"),
        (
            _set("policy/decision_templates/condition.payout_hold/variables", ["bogus"]),
            "unknown variables",
        ),
        (_set("policy/decision_templates/condition.payout_hold/variables", []), "uses undeclared"),
        (_drop("industries/_unknown"), "required as the fallback"),
        (_set("industries/weapons/id", "guns"), "does not match its key"),
        (_set("segments/smb/id", "enterprise"), "does not match its key"),
        (_dup_integration, "duplicate ids"),
        (_set("industries/retail_goods/integration_preferences", ["nope"]), "unknown integration"),
        (_set("regions/na/id", "zz"), "does not match its key"),
        (_drop("segments/enterprise"), "no segment pack"),
        (_dup_country, "appears in regions"),
        (_set("regions/na/prohibited_industries", ["nope"]), "unknown industries"),
        (
            _set("policy/corroboration_required_industries", ["nope"]),
            "corroboration_required_industries: unknown industries",
        ),
        (_set("regions/na/countries/CA/restricted_industries", ["nope"]), "unknown industries"),
        (_set("policy/thresholds/auto_approve_max", -1), "greater than or equal"),
    ],
)
def test_invalid_documents_are_rejected(
    baseline: Bundle, mutate: Callable[[Doc], None], message: str
) -> None:
    doc = baseline.to_document()
    mutate(doc)
    with pytest.raises(PackValidationError, match=message):
        make_bundle(doc)
