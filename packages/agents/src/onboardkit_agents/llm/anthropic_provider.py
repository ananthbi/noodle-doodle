"""Claude via the official ``anthropic`` SDK, with a forced tool call as the structured-output
channel.

Safety properties (PRD §9, ADR-0001, ADR-0015 baseline):
- The only tool is ``record_output`` whose input schema IS the output schema (business facts
only). There is
  no tool that changes decisions, limits, money or policy.
- The system prompt is cached (``cache_control: ephemeral``); tools + system form the cached prefix.
- Every response is validated twice: JSON Schema (the exact schema sent) and the pydantic model
  (``extra="forbid"``). Any failure, timeout, truncation, budget or rate-limit hit uses the
  deterministic fallback provider; we never guess or repair model output.
- Callers send only redacted text and fenced untrusted content (see
``onboardkit_agents.untrusted``).
"""

from __future__ import annotations

import copy
import html
import json
import os
import time
from collections.abc import Sequence
from typing import Any, cast

import anthropic
from anthropic.types import Message, MessageParam, TextBlockParam, ToolParam
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JsonSchemaError
from pydantic import BaseModel, ValidationError

from onboardkit_agents.budget import (
    BudgetLedger,
    ModelPricing,
    RateLimiter,
    estimate_tokens,
)
from onboardkit_agents.llm.base import CallContext, LLMProvider
from onboardkit_agents.models import (
    EvidenceBlock,
    InstructionBlock,
    LLMMessage,
    MerchantTextBlock,
    UntrustedBlock,
)
from onboardkit_agents.tracing import (
    AgentTrace,
    FallbackReason,
    LogTraceSink,
    TraceSink,
    Validation,
)

DEFAULT_MODEL = "claude-haiku-5-5"
TOOL_NAME = "record_output"
#: Hard ceiling on output tokens per call regardless of what a caller asks for.
MAX_OUTPUT_TOKENS = 1024


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline local ``$ref``s into a self-contained schema (no ``$defs``) for the tool
    input_schema."""
    defs: dict[str, Any] = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                target = copy.deepcopy(defs[ref.removeprefix("#/$defs/")])
                rest = {k: v for k, v in node.items() if k != "$ref"}
                return walk({**target, **rest})
            return {k: walk(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    out = walk(schema)
    return cast(dict[str, Any], out)


def render_message(msg: LLMMessage) -> str:
    parts: list[str] = []
    for block in msg.content:
        if isinstance(block, InstructionBlock):
            parts.append(block.text)
        elif isinstance(block, MerchantTextBlock):
            parts.append(f"<merchant_message>\n{html.escape(block.text)}\n</merchant_message>")
        elif isinstance(block, UntrustedBlock):
            parts.append(block.content.render())
        elif isinstance(block, EvidenceBlock):
            payload = block.evidence.model_dump_json()
            parts.append(f"<evidence>\n{html.escape(payload, quote=False)}\n</evidence>")
    return "\n\n".join(parts)


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self,
        *,
        client: anthropic.AsyncAnthropic,
        fallback: LLMProvider,
        ledger: BudgetLedger,
        limiter: RateLimiter,
        model: str | None = None,
        pricing: ModelPricing | None = None,
        sink: TraceSink | None = None,
    ) -> None:
        self._client = client
        self._fallback = fallback
        self._ledger = ledger
        self._limiter = limiter
        self.model = model or os.environ.get("ANTHROPIC_MODEL") or DEFAULT_MODEL
        self._pricing = pricing or ModelPricing.from_env()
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
        tool_schema = inline_refs(
            dict(input_schema) if input_schema else schema.model_json_schema()
        )
        rendered: list[MessageParam] = []
        for m in messages:
            if m.role == "user":
                rendered.append({"role": "user", "content": render_message(m)})
            else:
                rendered.append({"role": "assistant", "content": render_message(m)})
        out_cap = max(1, min(max_tokens, MAX_OUTPUT_TOKENS))
        est_in = estimate_tokens(
            system + json.dumps(tool_schema) + "".join(str(m["content"]) for m in rendered)
        )
        est_cost = self._pricing.cost(est_in, out_cap)

        if not self._limiter.allow(ctx.rate_key):
            return await self._fall_back(
                ctx,
                schema,
                started,
                "rate_limited",
                "not_attempted",
                system,
                messages,
                max_tokens,
                input_schema,
            )
        if not self._ledger.can_spend(ctx.session_id, est_in + out_cap, est_cost):
            return await self._fall_back(
                ctx,
                schema,
                started,
                "budget_exceeded",
                "not_attempted",
                system,
                messages,
                max_tokens,
                input_schema,
            )

        system_blocks: list[TextBlockParam] = [
            {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
        ]
        tools: list[ToolParam] = [
            {
                "name": TOOL_NAME,
                "description": "Record the structured result. This is the only way to answer.",
                "input_schema": tool_schema,
            }
        ]
        usage = (0, 0, 0, 0)
        try:
            resp: Message = await self._client.messages.create(
                model=self.model,
                max_tokens=out_cap,
                system=system_blocks,
                messages=rendered,
                tools=tools,
                tool_choice={"type": "tool", "name": TOOL_NAME, "disable_parallel_tool_use": True},
            )
        except anthropic.APITimeoutError:
            return await self._fall_back(
                ctx,
                schema,
                started,
                "timeout",
                "not_attempted",
                system,
                messages,
                max_tokens,
                input_schema,
            )
        except anthropic.APIError:
            return await self._fall_back(
                ctx,
                schema,
                started,
                "provider_error",
                "not_attempted",
                system,
                messages,
                max_tokens,
                input_schema,
            )

        u = resp.usage
        usage = (
            u.input_tokens,
            u.output_tokens,
            u.cache_creation_input_tokens or 0,
            u.cache_read_input_tokens or 0,
        )
        cost = self._pricing.cost(*usage)
        self._ledger.charge(ctx.session_id, usage[0] + usage[1] + usage[2] + usage[3], cost)

        if resp.stop_reason == "max_tokens":
            return await self._fall_back(
                ctx,
                schema,
                started,
                "output_truncated",
                "invalid",
                system,
                messages,
                max_tokens,
                input_schema,
                usage,
                cost,
            )
        tool_input = next(
            (b.input for b in resp.content if b.type == "tool_use" and b.name == TOOL_NAME), None
        )
        if tool_input is None:
            return await self._fall_back(
                ctx,
                schema,
                started,
                "no_tool_call",
                "invalid",
                system,
                messages,
                max_tokens,
                input_schema,
                usage,
                cost,
            )
        try:
            Draft202012Validator(tool_schema).validate(tool_input)
            result = schema.model_validate(tool_input)
        except (JsonSchemaError, ValidationError):
            return await self._fall_back(
                ctx,
                schema,
                started,
                "schema_invalid",
                "invalid",
                system,
                messages,
                max_tokens,
                input_schema,
                usage,
                cost,
            )
        self._record(ctx, schema, started, "valid", False, "none", usage, cost)
        return result

    async def _fall_back[T: BaseModel](
        self,
        ctx: CallContext,
        schema: type[T],
        started: float,
        reason: FallbackReason,
        validation: Validation,
        system: str,
        messages: Sequence[LLMMessage],
        max_tokens: int,
        input_schema: dict[str, object] | None,
        usage: tuple[int, int, int, int] = (0, 0, 0, 0),
        cost: float = 0.0,
    ) -> T:
        self._record(ctx, schema, started, validation, True, reason, usage, cost)
        return await self._fallback.structured(
            system, messages, schema, max_tokens, ctx=ctx, input_schema=input_schema
        )

    def _record(
        self,
        ctx: CallContext,
        schema: type[BaseModel],
        started: float,
        validation: Validation,
        fallback_used: bool,
        reason: FallbackReason,
        usage: tuple[int, int, int, int],
        cost: float,
    ) -> None:
        self._sink.record(
            AgentTrace(
                step=ctx.step,
                provider=self.name,
                model=self.model,
                schema=schema.__name__,
                input_tokens=usage[0],
                output_tokens=usage[1],
                cache_write_tokens=usage[2],
                cache_read_tokens=usage[3],
                cost_usd=cost,
                latency_ms=int((time.perf_counter() - started) * 1000),
                validation=validation,
                fallback_used=fallback_used,
                fallback_reason=reason,
                session_id=ctx.session_id,
            )
        )
