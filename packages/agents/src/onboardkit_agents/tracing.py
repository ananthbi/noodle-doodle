"""Per-call agent traces: provider, model, tokens, cost, latency and the validation result.

Every ``LLMProvider.structured`` call produces exactly one ``AgentTrace``. Traces carry no prompt
or output text: only names, counts, timings and codes, so they are safe to log, export to OTel and
store.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

import structlog
from opentelemetry import trace

Validation = Literal["valid", "invalid", "not_attempted"]
FallbackReason = Literal[
    "none",
    "provider_error",
    "timeout",
    "schema_invalid",
    "no_tool_call",
    "output_truncated",
    "budget_exceeded",
    "rate_limited",
    "unsupported_schema",
    "unfaithful_output",
]

_log = structlog.get_logger("onboardkit_agents")
_tracer = trace.get_tracer("onboardkit_agents")


@dataclass(frozen=True, slots=True)
class AgentTrace:
    step: str
    provider: str
    model: str
    schema: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: float
    latency_ms: int
    validation: Validation
    fallback_used: bool
    fallback_reason: FallbackReason = "none"
    session_id: str | None = None

    def as_attributes(self) -> dict[str, str | int | float | bool]:
        return {
            "agent.step": self.step,
            "gen_ai.system": self.provider,
            "gen_ai.request.model": self.model,
            "agent.schema": self.schema,
            "gen_ai.usage.input_tokens": self.input_tokens,
            "gen_ai.usage.output_tokens": self.output_tokens,
            "agent.cache_read_tokens": self.cache_read_tokens,
            "agent.cache_write_tokens": self.cache_write_tokens,
            "agent.cost_usd": self.cost_usd,
            "agent.latency_ms": self.latency_ms,
            "agent.validation": self.validation,
            "agent.fallback_used": self.fallback_used,
            "agent.fallback_reason": self.fallback_reason,
        }


class TraceSink(Protocol):
    def record(self, trace: AgentTrace) -> None: ...


class LogTraceSink:
    """Default sink: one structlog line + one OTel span event per call. No content, only
    metadata."""

    def record(self, trace: AgentTrace) -> None:
        attrs = trace.as_attributes()
        span = _tracer.start_span("agent.llm_call", attributes=attrs)
        span.end()
        _log.info(
            "agent.llm_call",
            step=trace.step,
            provider=trace.provider,
            model=trace.model,
            input_tokens=trace.input_tokens,
            output_tokens=trace.output_tokens,
            cost_usd=trace.cost_usd,
            latency_ms=trace.latency_ms,
            validation=trace.validation,
            fallback_used=trace.fallback_used,
            fallback_reason=trace.fallback_reason,
        )


class CollectingTraceSink:
    """Keeps traces in memory (tests, and the intake agent's per-run trace list). Forwards to
    ``inner``."""

    def __init__(self, inner: TraceSink | None = None) -> None:
        self.traces: list[AgentTrace] = []
        self._inner = inner

    def record(self, trace: AgentTrace) -> None:
        self.traces.append(trace)
        if self._inner is not None:
            self._inner.record(trace)

    def snapshot(self) -> Sequence[AgentTrace]:
        return tuple(self.traces)
