"""Shared fixtures. Synthetic data only."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from onboardkit_policy import (
    Bundle,
    CheckResult,
    EffectivePolicy,
    MerchantProfile,
    Segment,
    Signal,
    compose,
    load_bundle,
)
from onboardkit_policy.models import CheckStatus

REPO = Path(__file__).resolve().parents[3]


class Factory:
    """Builds profiles, effective policies and check results against one bundle."""

    def __init__(self, bundle: Bundle) -> None:
        self.bundle = bundle

    def profile(self, **overrides: Any) -> MerchantProfile:
        base: dict[str, Any] = {
            "business_name": "Synthetic Candle Co",
            "industry_id": "retail_goods",
            "industry_confidence": 0.9,
            "segment": Segment.SOLE_PROP,
            "country": "US",
            "channels": ("social", "in_person"),
            "confirmed": True,
        }
        base.update(overrides)
        return MerchantProfile(**base)

    def eff(self, bundle: Bundle | None = None, **overrides: Any) -> EffectivePolicy:
        result = compose(bundle or self.bundle, self.profile(**overrides))
        assert isinstance(result, EffectivePolicy)
        return result

    @staticmethod
    def check(name: str, status: CheckStatus = "pass", **extra: Any) -> CheckResult:
        if name == "sanctions" and status != "error":
            extra.setdefault("match_score", 0.0)
            extra.setdefault("secondary_attribute_match", False)
        return CheckResult(check=name, status=status, **extra)

    def passing(self, eff: EffectivePolicy, **replace: CheckResult) -> list[CheckResult]:
        return [replace.get(name, self.check(name)) for name in eff.required_checks]

    @staticmethod
    def signals(*codes: str) -> Sequence[Signal]:
        return [Signal(code=c, source="intake") for c in codes]


@pytest.fixture(scope="session")
def packs_dir() -> Path:
    return REPO / "packs"


@pytest.fixture(scope="session")
def tenants_dir() -> Path:
    return REPO / "tenants"


@pytest.fixture(scope="session")
def schemas_dir() -> Path:
    return REPO / "packages" / "contracts" / "packs"


@pytest.fixture(scope="session")
def baseline(packs_dir: Path) -> Bundle:
    return load_bundle(packs_dir)


@pytest.fixture(scope="session")
def f(baseline: Bundle) -> Factory:
    return Factory(baseline)
