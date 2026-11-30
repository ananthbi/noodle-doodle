"""Anthropic mode for evals: replay recorded model outputs, or call the real API on demand.

CI never calls a model (ADR-0015, decision D1). ``--provider anthropic`` replays responses stored
under ``evals/recordings/anthropic`` through the real ``AnthropicProvider`` (same schema validation,
budgets and offline fallback). A request with no recording raises a connection error, which the
provider treats like any outage: it falls back to the offline provider and the trace says so, and
the report shows how many calls were replayed.

``--live`` (needs ``ANTHROPIC_API_KEY`` in the environment, never in the repo) calls the API for
requests with no recording; ``--record`` also saves those responses. Live runs are capped by a
global USD budget on top of the per-session budget.

Recordings hold only what the model returned for synthetic eval inputs, keyed by a sha256 of the
exact request (model, system, messages, tools), so a prompt or schema change misses the cache.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import anthropic
import httpx2
from anthropic.types import Message

from onboardkit_agents.budget import (
    BudgetLedger,
    InMemoryBudgetLedger,
    ModelPricing,
    SlidingWindowRateLimiter,
)
from onboardkit_agents.knowledge import IntakeKnowledge
from onboardkit_agents.llm import AnthropicProvider, LLMProvider, OfflineProvider
from onboardkit_agents.tracing import TraceSink
from onboardkit_evals.pipeline import ProviderBuilder

DEFAULT_RECORDINGS = Path(__file__).resolve().parents[2] / "recordings" / "anthropic"


def request_key(kwargs: dict[str, Any]) -> str:
    payload = {k: kwargs.get(k) for k in ("model", "system", "messages", "tools", "tool_choice")}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class RecordingStore:
    directory: Path

    def path(self, key: str) -> Path:
        return self.directory / f"{key[:32]}.json"

    def get(self, key: str) -> dict[str, Any] | None:
        p = self.path(key)
        if not p.is_file():
            return None
        data: dict[str, Any] = json.loads(p.read_text("utf-8"))
        return data if data.get("key") == key else None

    def put(self, key: str, model: str, response: dict[str, Any]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        body = {"key": key, "model": model, "response": response}
        self.path(key).write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", "utf-8")


@dataclass
class ReplayStats:
    replayed: int = 0
    live: int = 0
    recorded: int = 0
    missing: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def bump(self, name: str) -> None:
        with self._lock:
            setattr(self, name, getattr(self, name) + 1)


class _ReplayMessages:
    def __init__(
        self,
        store: RecordingStore,
        stats: ReplayStats,
        live: anthropic.AsyncAnthropic | None,
        record: bool,
    ) -> None:
        self._store = store
        self._stats = stats
        self._live = live
        self._record = record

    async def create(self, **kwargs: Any) -> Message:
        key = request_key(kwargs)
        hit = self._store.get(key)
        if hit is not None:
            self._stats.bump("replayed")
            return Message.model_validate(hit["response"])
        if self._live is None:
            self._stats.bump("missing")
            raise anthropic.APIConnectionError(
                message="no recorded response for this request",
                request=httpx2.Request("POST", "https://replay.invalid/v1/messages"),
            )
        resp: Message = await self._live.messages.create(**kwargs)
        self._stats.bump("live")
        if self._record:
            self._store.put(key, str(kwargs.get("model")), resp.model_dump(mode="json"))
            self._stats.bump("recorded")
        return resp


class ReplayClient:
    """Duck-types the part of ``anthropic.AsyncAnthropic`` the provider uses."""

    def __init__(
        self,
        store: RecordingStore,
        stats: ReplayStats,
        live: anthropic.AsyncAnthropic | None = None,
        record: bool = False,
    ) -> None:
        self.messages = _ReplayMessages(store, stats, live, record)


@dataclass
class GlobalCapLedger:
    """Per-session limits from ``inner`` plus a cap on the whole eval run's spend."""

    inner: BudgetLedger
    max_cost_usd: float
    spent_usd: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def can_spend(self, session_id: str, est_tokens: int, est_cost_usd: float) -> bool:
        with self._lock:
            if self.spent_usd + est_cost_usd > self.max_cost_usd:
                return False
        return self.inner.can_spend(session_id, est_tokens, est_cost_usd)

    def charge(self, session_id: str, tokens: int, cost_usd: float) -> None:
        with self._lock:
            self.spent_usd += cost_usd
        self.inner.charge(session_id, tokens, cost_usd)


def offline_builder() -> ProviderBuilder:
    def build(knowledge: IntakeKnowledge, sink: TraceSink) -> LLMProvider:
        return OfflineProvider(knowledge, sink=sink)

    return build


def anthropic_builder(
    *,
    recordings: Path,
    stats: ReplayStats,
    model: str | None,
    api_key: str | None,
    record: bool,
    max_cost_usd: float,
) -> tuple[ProviderBuilder, GlobalCapLedger]:
    live = (
        anthropic.AsyncAnthropic(api_key=api_key, timeout=20.0, max_retries=1) if api_key else None
    )
    client = ReplayClient(RecordingStore(recordings), stats, live=live, record=record)
    ledger = GlobalCapLedger(InMemoryBudgetLedger(), max_cost_usd)
    limiter = SlidingWindowRateLimiter()
    pricing = ModelPricing.from_env()

    def build(knowledge: IntakeKnowledge, sink: TraceSink) -> LLMProvider:
        return AnthropicProvider(
            client=cast(anthropic.AsyncAnthropic, client),
            fallback=OfflineProvider(knowledge, sink=sink),
            ledger=ledger,
            limiter=limiter,
            model=model,
            pricing=pricing,
            sink=sink,
        )

    return build, ledger
