"""LLM providers: ``OfflineProvider`` (deterministic) and ``AnthropicProvider`` (with offline
fallback)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Literal

import anthropic

from onboardkit_agents.budget import (
    BudgetLedger,
    InMemoryBudgetLedger,
    ModelPricing,
    RateLimiter,
    SlidingWindowRateLimiter,
)
from onboardkit_agents.knowledge import IntakeKnowledge
from onboardkit_agents.llm.anthropic_provider import AnthropicProvider
from onboardkit_agents.llm.base import CallContext, LLMError, LLMProvider, UnsupportedSchemaError
from onboardkit_agents.llm.offline import OfflineProvider
from onboardkit_agents.tracing import LogTraceSink, TraceSink

__all__ = [
    "AnthropicProvider",
    "CallContext",
    "LLMError",
    "LLMFactory",
    "LLMProvider",
    "OfflineProvider",
    "UnsupportedSchemaError",
]

LLM_TIMEOUT_S = 20.0


@dataclass
class LLMFactory:
    """Builds a provider bound to one bundle's knowledge, sharing the client, ledger and limiter.

    ``LLM_PROVIDER=offline`` (default) or ``anthropic``. ``anthropic`` without
    ``ANTHROPIC_API_KEY`` is a
    configuration error outside local/test and degrades to offline in local/test.
    """

    kind: Literal["offline", "anthropic"] = "offline"
    api_key: str | None = None
    model: str | None = None
    ledger: BudgetLedger = field(default_factory=InMemoryBudgetLedger)
    limiter: RateLimiter = field(default_factory=SlidingWindowRateLimiter)
    pricing: ModelPricing = field(default_factory=ModelPricing.from_env)
    _client: anthropic.AsyncAnthropic | None = None

    @classmethod
    def from_env(cls) -> LLMFactory:
        kind = os.environ.get("LLM_PROVIDER", "offline").strip().lower()
        key = os.environ.get("ANTHROPIC_API_KEY") or None
        env = os.environ.get("ENV", "local")
        if kind == "anthropic" and key is None:
            if env not in ("local", "test"):
                raise RuntimeError("LLM_PROVIDER=anthropic requires ANTHROPIC_API_KEY")
            kind = "offline"
        if kind not in ("offline", "anthropic"):
            raise RuntimeError(f"unknown LLM_PROVIDER {kind!r}")
        return cls(
            kind="anthropic" if kind == "anthropic" else "offline",
            api_key=key,
            model=os.environ.get("ANTHROPIC_MODEL") or None,
        )

    def build(self, knowledge: IntakeKnowledge, sink: TraceSink | None = None) -> LLMProvider:
        trace_sink = sink or LogTraceSink()
        offline = OfflineProvider(knowledge, sink=trace_sink)
        if self.kind == "offline":
            return offline
        if self._client is None:
            self._client = anthropic.AsyncAnthropic(
                api_key=self.api_key,
                timeout=LLM_TIMEOUT_S,
                max_retries=1,
            )
        return AnthropicProvider(
            client=self._client,
            fallback=offline,
            ledger=self.ledger,
            limiter=self.limiter,
            model=self.model,
            pricing=self.pricing,
            sink=trace_sink,
        )
