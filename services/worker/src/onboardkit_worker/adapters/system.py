"""Clock and id adapters (production: real UTC clock, prefixed UUIDv7 from onboardkit_core)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from onboardkit_core.ids import new_id


class UtcClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class CoreIds:
    def new(self, prefix: Literal["msg", "dec", "pay"]) -> str:
        return new_id(prefix)
