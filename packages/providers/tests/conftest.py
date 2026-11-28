from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from onboardkit_providers.http import VendorHttpClient
from onboardkit_providers.resilience import CircuitBreaker, RetryPolicy

FIXTURES = Path(__file__).parent / "fixtures"


class Fixtures:
    """Doc-derived vendor responses (see fixtures/README.md)."""

    @staticmethod
    def json(name: str) -> dict[str, Any]:
        data: dict[str, Any] = json.loads((FIXTURES / name).read_text())
        return data

    @staticmethod
    def raw(name: str) -> bytes:
        return (FIXTURES / name).read_bytes()


@pytest.fixture
def fx() -> Fixtures:
    return Fixtures()


async def _no_sleep(_: float) -> None:
    return None


@pytest.fixture
def make_client() -> Callable[..., VendorHttpClient]:
    def _make(vendor: str, base_url: str, **kwargs: Any) -> VendorHttpClient:
        kwargs.setdefault("sleep", _no_sleep)
        kwargs.setdefault("retry", RetryPolicy(max_attempts=3))
        kwargs.setdefault("breaker", CircuitBreaker(failure_threshold=5))
        return VendorHttpClient(vendor, base_url, **kwargs)

    return _make
