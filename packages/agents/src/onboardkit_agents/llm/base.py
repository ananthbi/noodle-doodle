"""The LLM provider interface.

A provider turns (system prompt, typed messages) into an instance of a pydantic schema, or raises.
It has no tools that act on the world: the only "tool" a model ever sees is the output schema
itself, and that schema contains business facts only (ADR-0001).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel

from onboardkit_agents.models import LLMMessage


class LLMError(Exception):
    """Base class for provider failures. The fallback path catches these."""


class UnsupportedSchemaError(LLMError):
    """The (offline) provider has no deterministic extractor for the requested schema."""


@dataclass(frozen=True, slots=True)
class CallContext:
    """Who the call is for. Ids only; used for budgets, rate limits and traces."""

    step: str
    session_id: str
    rate_key: str


class LLMProvider(Protocol):
    name: str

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
        """Return a schema-valid ``T``. ``input_schema`` optionally narrows the JSON Schema sent
        to the
        model (e.g. an enum of allowed industry ids); the result must validate against it as
        well."""
        ...
