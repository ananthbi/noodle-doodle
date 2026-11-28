"""The durable-execution surface the workflow logic needs, so the logic is testable without
Postgres.

``DbosRuntime`` maps it onto DBOS Transact (``run_step_async`` / ``recv_async``). Tests use an
inline fake that runs steps directly and serves queued messages.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class StepPolicy:
    """Explicit timeout and retry policy for one step (ADR-0005)."""

    timeout_s: float
    retries: bool = True
    max_attempts: int = 3
    interval_s: float = 1.0
    backoff: float = 2.0


class Runtime(Protocol):
    async def step[R](
        self, name: str, policy: StepPolicy, fn: Callable[..., Coroutine[Any, Any, R]], *args: Any
    ) -> R:
        """Run ``fn(*args)`` as a checkpointed step: on replay the recorded result is returned."""
        ...

    async def recv(self, topic: str, timeout_s: float) -> Any:
        """Durably wait for one message on ``topic``; ``None`` on timeout."""
        ...


class DbosRuntime:
    async def step[R](
        self, name: str, policy: StepPolicy, fn: Callable[..., Coroutine[Any, Any, R]], *args: Any
    ) -> R:
        from dbos import DBOS, StepOptions

        options: StepOptions = {
            "name": name,
            "retries_allowed": policy.retries,
            "max_attempts": policy.max_attempts,
            "interval_seconds": policy.interval_s,
            "backoff_rate": policy.backoff,
            "timeout_seconds": policy.timeout_s,
        }
        result: R = await DBOS.run_step_async(options, fn, *args)
        return result

    async def recv(self, topic: str, timeout_s: float) -> Any:
        from dbos import DBOS

        return await DBOS.recv_async(topic, timeout_seconds=max(0.0, timeout_s))
