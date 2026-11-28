"""Per-session token/cost budgets and per-merchant rate limits for model calls (PRD §9, ADR-0015
baseline).

When a budget or rate limit would be exceeded, the provider does not call the model: it uses the
deterministic fallback and records ``fallback_reason`` in the trace. Budgets never block onboarding.

The in-memory implementations are correct for one worker process. A multi-instance deployment
needs the Redis-backed versions (same protocols); see docs/plan/coordination.md.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ModelPricing:
    """USD per million tokens. Defaults are placeholders: set them from the current Anthropic
    price list
    via env (``LLM_PRICE_*``) before relying on cost numbers."""

    input_per_mtok: float = 1.0
    output_per_mtok: float = 5.0
    cache_write_per_mtok: float = 1.25
    cache_read_per_mtok: float = 0.10

    @classmethod
    def from_env(cls) -> ModelPricing:
        def f(name: str, default: float) -> float:
            raw = os.environ.get(name)
            return float(raw) if raw else default

        d = cls()
        return cls(
            input_per_mtok=f("LLM_PRICE_INPUT_PER_MTOK_USD", d.input_per_mtok),
            output_per_mtok=f("LLM_PRICE_OUTPUT_PER_MTOK_USD", d.output_per_mtok),
            cache_write_per_mtok=f("LLM_PRICE_CACHE_WRITE_PER_MTOK_USD", d.cache_write_per_mtok),
            cache_read_per_mtok=f("LLM_PRICE_CACHE_READ_PER_MTOK_USD", d.cache_read_per_mtok),
        )

    def cost(
        self, input_tokens: int, output_tokens: int, cache_write: int = 0, cache_read: int = 0
    ) -> float:
        usd = (
            input_tokens * self.input_per_mtok
            + output_tokens * self.output_per_mtok
            + cache_write * self.cache_write_per_mtok
            + cache_read * self.cache_read_per_mtok
        ) / 1_000_000
        return round(usd, 6)


@dataclass(frozen=True, slots=True)
class BudgetLimits:
    max_tokens_per_session: int = 60_000
    max_cost_usd_per_session: float = 0.05
    max_input_tokens_per_call: int = 12_000


@dataclass(slots=True)
class _Usage:
    tokens: int = 0
    cost_usd: float = 0.0


class BudgetLedger(Protocol):
    def can_spend(self, session_id: str, est_tokens: int, est_cost_usd: float) -> bool: ...

    def charge(self, session_id: str, tokens: int, cost_usd: float) -> None: ...


@dataclass
class InMemoryBudgetLedger:
    limits: BudgetLimits = field(default_factory=BudgetLimits)
    _usage: dict[str, _Usage] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def can_spend(self, session_id: str, est_tokens: int, est_cost_usd: float) -> bool:
        if est_tokens > self.limits.max_input_tokens_per_call:
            return False
        with self._lock:
            u = self._usage.get(session_id, _Usage())
            return (
                u.tokens + est_tokens <= self.limits.max_tokens_per_session
                and u.cost_usd + est_cost_usd <= self.limits.max_cost_usd_per_session
            )

    def charge(self, session_id: str, tokens: int, cost_usd: float) -> None:
        with self._lock:
            u = self._usage.setdefault(session_id, _Usage())
            u.tokens += tokens
            u.cost_usd += cost_usd

    def usage(self, session_id: str) -> tuple[int, float]:
        with self._lock:
            u = self._usage.get(session_id, _Usage())
            return u.tokens, u.cost_usd


class RateLimiter(Protocol):
    def allow(self, key: str) -> bool: ...


@dataclass
class SlidingWindowRateLimiter:
    """At most ``max_calls`` model calls per ``window_s`` per key (merchant id)."""

    max_calls: int = 10
    window_s: float = 60.0
    _hits: dict[str, deque[float]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def allow(self, key: str, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and t - q[0] >= self.window_s:
                q.popleft()
            if len(q) >= self.max_calls:
                return False
            q.append(t)
            return True


def estimate_tokens(text: str) -> int:
    """Conservative pre-call estimate (≈3 chars/token) used only for budget gating."""
    return len(text) // 3 + 1
