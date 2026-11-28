"""OpenSanctions `/match` adapter (https://api.opensanctions.org/#tag/Matching).

Returns only status + the best match score. Matched-entity captions, ids and properties are dropped
here so they never reach the case, events or logs. Whether a score is a strong match (legal decline)
or a review is decided by the policy engine from pack thresholds, not by this adapter.
"""

from __future__ import annotations

from typing import Any

from onboardkit_policy import CheckResult
from onboardkit_providers.errors import VendorResponseInvalidError
from onboardkit_providers.http import VendorHttpClient, json_object
from onboardkit_providers.models import ScreeningSubject
from onboardkit_providers.results import check_result

_SCHEMA = {"person": "Person", "company": "Company"}
QUERY_ID = "q"
_SECONDARY = ("dob", "birth", "country", "jurisdiction", "identifier", "registration")
_NEGATIVE = ("mismatch", "disjoint")


def build_match_query(subject: ScreeningSubject) -> dict[str, Any]:
    props: dict[str, list[str]] = {"name": [subject.name]}
    if subject.birth_date and subject.entity_type == "person":
        props["birthDate"] = [subject.birth_date]
    if subject.country:
        key = "nationality" if subject.entity_type == "person" else "jurisdiction"
        props[key] = [subject.country.lower()]
    return {"queries": {QUERY_ID: {"schema": _SCHEMA[subject.entity_type], "properties": props}}}


class OpenSanctionsScreening:
    name = "opensanctions"

    def __init__(
        self,
        client: VendorHttpClient,
        *,
        dataset: str = "default",
        algorithm: str = "logic-v1",
    ) -> None:
        self._http = client
        self._dataset = dataset
        self._algorithm = algorithm

    async def screen(self, subject: ScreeningSubject) -> CheckResult:
        # /match is a read: safe to retry without an idempotency key.
        resp = await self._http.request(
            "match",
            "POST",
            f"/match/{self._dataset}",
            params={"algorithm": self._algorithm},
            json=build_match_query(subject),
        )
        body = json_object(resp, self.name, "match")
        try:
            results = body["responses"][QUERY_ID]["results"]
            if not isinstance(results, list):
                raise TypeError("results")
            ranked = sorted(results, key=lambda r: float(r["score"]), reverse=True)
            matched = any(bool(r.get("match")) for r in ranked)
        except (KeyError, TypeError, ValueError) as exc:
            raise VendorResponseInvalidError(self.name, "match", "unexpected shape") from exc
        if not ranked:
            return check_result("sanctions", "pass", provider=self.name, match_score=0.0)
        best = ranked[0]
        return check_result(
            "sanctions",
            "review" if matched else "pass",
            provider=self.name,
            match_score=round(min(max(float(best["score"]), 0.0), 1.0), 4),
            secondary_attribute_match=secondary_attribute_match(subject, best.get("features")),
        )


def secondary_attribute_match(subject: ScreeningSubject, features: object) -> bool:
    """Conservative: True only if a DOB/country/identifier feature scored positively and no
    mismatch/disjoint feature fired. Anything uncertain is False, which caps the outcome at human
    review (the engine only auto-declines strong matches with a secondary attribute match)."""
    if not (subject.birth_date or subject.country) or not isinstance(features, dict):
        return False
    positive = negative = False
    for name, value in features.items():
        try:
            weight = float(value)
        except (TypeError, ValueError):
            continue
        key = str(name).lower()
        if weight > 0 and any(t in key for t in _NEGATIVE):
            negative = True
        elif weight > 0 and any(t in key for t in _SECONDARY):
            positive = True
    return positive and not negative
