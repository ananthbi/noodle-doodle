"""Clock and id adapters (production: real UTC clock, prefixed UUIDv7 from onboardkit_core)."""

from __future__ import annotations

from datetime import UTC, datetime

from onboardkit_core.ids import new_id
from onboardkit_worker.ports import IdPrefix


class UtcClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class CoreIds:
    def new(self, prefix: IdPrefix) -> str:
        return new_id(prefix)
