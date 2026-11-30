"""Deterministic offline provider. Same input, same output, no network, no cost."""

from __future__ import annotations

import time
from collections.abc import Sequence

from pydantic import BaseModel

from onboardkit_agents.heuristics import extract_profile
from onboardkit_agents.knowledge import IntakeKnowledge
from onboardkit_agents.llm.base import CallContext, UnsupportedSchemaError
from onboardkit_agents.models import (
    EvidenceBlock,
    FencedContent,
    LLMMessage,
    MerchantTextBlock,
    ProfileExtraction,
    UntrustedBlock,
)
from onboardkit_agents.summary import SummaryDraft
from onboardkit_agents.summary_offline import summarize_evidence
from onboardkit_agents.tracing import AgentTrace, LogTraceSink, TraceSink

OFFLINE_MODEL = "heuristic-v1"


class OfflineProvider:
    name = "offline"

    def __init__(self, knowledge: IntakeKnowledge, sink: TraceSink | None = None) -> None:
        self._knowledge = knowledge
        self._sink: TraceSink = sink or LogTraceSink()

    async def structured[T: BaseModel](
        self,
        system: str,
        messages: Sequence[LLMMessage],
        schema: type[T],
        max_tokens: int,
        *,
        ctx: CallContext,
        input_schema: dict[str, object] | None = None,
    ) -> T:
        started = time.perf_counter()
        if issubclass(schema, SummaryDraft):
            evidence = next(
                (
                    b.evidence
                    for m in messages
                    if m.role == "user"
                    for b in m.content
                    if isinstance(b, EvidenceBlock)
                ),
                None,
            )
            if evidence is None:
                self._record(ctx, schema, started, "not_attempted", "unsupported_schema")
                raise UnsupportedSchemaError(f"{schema.__name__} needs an evidence block")
            summary = schema.model_validate(summarize_evidence(evidence).model_dump())
            self._record(ctx, schema, started, "valid", "none")
            return summary
        if not issubclass(schema, ProfileExtraction):
            self._record(ctx, schema, started, "not_attempted", "unsupported_schema")
            raise UnsupportedSchemaError(schema.__name__)
        merchant: list[str] = []
        pages: list[FencedContent] = []
        for msg in messages:
            if msg.role != "user":
                continue
            for block in msg.content:
                if isinstance(block, MerchantTextBlock):
                    merchant.append(block.text)
                elif isinstance(block, UntrustedBlock):
                    pages.append(block.content)
        extracted = extract_profile("\n".join(merchant), pages, self._knowledge)
        result = schema.model_validate(extracted.model_dump())
        self._record(ctx, schema, started, "valid", "none")
        return result

    def _record(
        self,
        ctx: CallContext,
        schema: type[BaseModel],
        started: float,
        validation: str,
        reason: str,
    ) -> None:
        self._sink.record(
            AgentTrace(
                step=ctx.step,
                provider=self.name,
                model=OFFLINE_MODEL,
                schema=schema.__name__,
                input_tokens=0,
                output_tokens=0,
                cache_read_tokens=0,
                cache_write_tokens=0,
                cost_usd=0.0,
                latency_ms=int((time.perf_counter() - started) * 1000),
                validation="valid" if validation == "valid" else "not_attempted",
                fallback_used=False,
                fallback_reason="none" if reason == "none" else "unsupported_schema",
                session_id=ctx.session_id,
            )
        )
