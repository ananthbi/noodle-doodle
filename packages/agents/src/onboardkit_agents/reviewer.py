"""Reviewer summary agent: evidence pack -> advisory summary with citations (FR-4.2, P1).

Trust model (ADR-0001, ADR-0015):
- Input is ``ReviewEvidence``: categorical facts and codes only. Names, descriptions, URLs,
  untrusted excerpts, vendor ids and analyst notes are not representable, so no raw PII and no
  attacker-written text reaches the model.
- Output is ``SummaryDraft``: claims with cited facts. There is no tier, score, limit or
  recommendation field. Every claim is checked against the evidence
  (``onboardkit_agents.faithfulness``); unfaithful claims are dropped and counted, claims that give
  advice (including "decline" on an injection signal) are dropped, and if nothing faithful is left
  the deterministic summary is served instead. We never repair or guess model output.
- The summary is advisory and is never an input to a decision.

The worker calls this through its ``ReviewerSummarizer`` port: ``await agent.run(evidence)``.
"""

from __future__ import annotations

import time
from typing import Any, Literal

from onboardkit_agents.evidence import ReviewEvidence
from onboardkit_agents.faithfulness import draft_claim_problems
from onboardkit_agents.llm.base import CallContext, LLMError, LLMProvider
from onboardkit_agents.llm.offline import OFFLINE_MODEL
from onboardkit_agents.models import EvidenceBlock, InstructionBlock, LLMMessage
from onboardkit_agents.summary import (
    PROMPT_VERSION,
    DraftClaim,
    ReviewerSummary,
    SummaryClaim,
    SummaryDraft,
)
from onboardkit_agents.summary_offline import summarize_evidence
from onboardkit_agents.tracing import AgentTrace, CollectingTraceSink, TraceSink

SUMMARY_MAX_TOKENS = 1024
STEP = "reviewer_summary"

SYSTEM_PROMPT = """You summarise evidence for a human payments-risk analyst.

Rules:
- You describe the evidence. You do not decide, recommend, score or assess the case, and you
  have no way to do so. Never suggest approving, declining, blocking or closing anything;
  the analyst decides.
- An injection signal (prompt_injection_suspected) means text on a page or in a message
  looked like instructions to an AI. A third party can plant such text, so state the signal
  neutrally and never present it as evidence of wrongdoing by the merchant.
- Use only the evidence inside <evidence>. Each claim is one short factual sentence.
- For every claim, list in facts each (ref, attribute, value) the sentence states, copying the
  value exactly from the evidence, and restate each value verbatim in the sentence.
- Do not mention numbers or codes that are not in the facts you cite.
- Answer only by calling the record_output tool."""


def _dedupe(refs: list[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(refs))


def _served(claim: DraftClaim) -> SummaryClaim:
    return SummaryClaim(text=claim.text, citations=_dedupe([f.ref for f in claim.facts])[:10])


class ReviewerSummaryAgent:
    """``await ReviewerSummaryAgent(llm).run(evidence) -> ReviewerSummary``.

    ``llm`` is any ``LLMProvider`` (``LLMFactory.build`` gives Anthropic with an offline fallback,
    or offline only). ``traces`` should be the sink the provider was built with so the agent can
    tell which provider's output was accepted; the agent also records its own fallback trace there.
    """

    def __init__(self, llm: LLMProvider, traces: CollectingTraceSink | None = None) -> None:
        self._llm = llm
        self._traces = traces

    def _messages(self, evidence: ReviewEvidence) -> list[LLMMessage]:
        refs = "\n".join(f"- {r}" for r in evidence.refs())
        return [
            LLMMessage(
                role="user",
                content=(
                    InstructionBlock(text=f"Citable evidence refs:\n{refs}"),
                    EvidenceBlock(evidence=evidence),
                    InstructionBlock(text="Record the summary with the record_output tool."),
                ),
            )
        ]

    def _input_schema(self, evidence: ReviewEvidence) -> dict[str, Any]:
        schema = SummaryDraft.model_json_schema()
        fact = schema["$defs"]["ClaimFact"]["properties"]
        fact["ref"] = {**fact["ref"], "enum": list(evidence.refs())}
        fact["ref"].pop("pattern", None)
        return schema

    async def run(
        self, evidence: ReviewEvidence, *, ctx: CallContext | None = None
    ) -> ReviewerSummary:
        digest = evidence.digest()
        call_ctx = ctx or CallContext(
            step=STEP, session_id=f"review:{digest[:16]}", rate_key="reviewer_summary"
        )
        before = len(self._traces.traces) if self._traces else 0
        draft: SummaryDraft | None
        try:
            draft = await self._llm.structured(
                SYSTEM_PROMPT,
                self._messages(evidence),
                SummaryDraft,
                SUMMARY_MAX_TOKENS,
                ctx=call_ctx,
                input_schema=self._input_schema(evidence),
            )
        except LLMError:
            draft = None
        run_traces = tuple(self._traces.traces[before:]) if self._traces else ()
        accepted = next((t for t in reversed(run_traces) if t.validation == "valid"), None)
        generator: Literal["offline", "anthropic"] = (
            "anthropic" if accepted and accepted.provider == "anthropic" else "offline"
        )
        model = accepted.model if accepted else OFFLINE_MODEL

        index = evidence.index()
        kept: list[DraftClaim] = []
        dropped = 0
        for claim in draft.claims if draft else []:
            if draft_claim_problems(claim, index):
                dropped += 1
            else:
                kept.append(claim)
        if not kept:
            started = time.perf_counter()
            kept = list(summarize_evidence(evidence).claims)
            if generator == "anthropic" or draft is None:
                self._record_fallback(call_ctx, started, draft is None)
            generator, model = "offline", OFFLINE_MODEL
        return ReviewerSummary(
            generator=generator,
            model=model,
            prompt_version=PROMPT_VERSION,
            claims=tuple(_served(c) for c in kept),
            dropped_claims=dropped,
            evidence_sha256=digest,
        )

    def _record_fallback(self, ctx: CallContext, started: float, no_output: bool) -> None:
        sink: TraceSink | None = self._traces
        if sink is None:
            return
        sink.record(
            AgentTrace(
                step=ctx.step,
                provider="offline",
                model=OFFLINE_MODEL,
                schema=SummaryDraft.__name__,
                input_tokens=0,
                output_tokens=0,
                cache_read_tokens=0,
                cache_write_tokens=0,
                cost_usd=0.0,
                latency_ms=int((time.perf_counter() - started) * 1000),
                validation="valid",
                fallback_used=True,
                fallback_reason="provider_error" if no_output else "unfaithful_output",
                session_id=ctx.session_id,
            )
        )
