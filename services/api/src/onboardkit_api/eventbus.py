"""Live case-event notifications (Redis pub/sub on `case:{case_id}`).

Notifications only carry `{"case_id", "seq"}`; the SSE stream always reads events from the
`case_events` table, so a lost notification delays delivery (until the next poll) but never loses or
reorders an event.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Protocol

from redis.exceptions import RedisError

from onboardkit_core.case_events import CaseEventRecord, notification
from onboardkit_core.constants import case_channel
from onboardkit_core.log import get_logger

log = get_logger(__name__)
POLL_INTERVAL_S = 1.0


class Subscription(Protocol):
    async def next_seq(self, timeout_s: float) -> int | None:
        """The seq from the next notification, or None on timeout."""
        ...


class EventBus(Protocol):
    def subscribe(self, case_id: str) -> AbstractAsyncContextManager[Subscription]: ...
    async def publish(self, record: CaseEventRecord) -> None: ...
    async def ping(self) -> bool: ...


class _RedisSubscription:
    def __init__(self, pubsub: Any) -> None:
        self._pubsub = pubsub

    async def next_seq(self, timeout_s: float) -> int | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while (remaining := deadline - loop.time()) > 0:
            try:
                msg = await self._pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=remaining
                )
            except (OSError, RedisError):
                # Redis went away mid-stream: degrade to polling the table.
                await asyncio.sleep(min(remaining, POLL_INTERVAL_S))
                return None
            if msg is None:
                continue  # timeout, or a swallowed subscribe confirmation
            try:
                return int(json.loads(msg["data"])["seq"])
            except (ValueError, KeyError, TypeError):
                continue
        return None


class RedisEventBus:
    def __init__(self, redis: Any) -> None:
        self._redis = redis

    @asynccontextmanager
    async def subscribe(self, case_id: str) -> AsyncIterator[Subscription]:
        pubsub = self._redis.pubsub()
        try:
            await pubsub.subscribe(case_channel(case_id))
        except (OSError, RedisError):
            # No Redis: the stream still works by polling the table (slower, never lossy).
            log.warning("sse.redis_unavailable", case_id=case_id)
            await pubsub.aclose()
            yield _PollingSubscription()
            return
        try:
            yield _RedisSubscription(pubsub)
        finally:
            with contextlib.suppress(OSError, RedisError):
                await pubsub.unsubscribe(case_channel(case_id))
            await pubsub.aclose()

    async def publish(self, record: CaseEventRecord) -> None:
        await self._redis.publish(case_channel(record.case_id), notification(record))

    async def ping(self) -> bool:
        return bool(await self._redis.ping())


class _PollingSubscription:
    async def next_seq(self, timeout_s: float) -> int | None:
        await asyncio.sleep(min(timeout_s, POLL_INTERVAL_S))
        return None


class PollingEventBus:
    """Fallback with no Redis: the stream re-reads the table every second."""

    @asynccontextmanager
    async def subscribe(self, case_id: str) -> AsyncIterator[Subscription]:
        yield _PollingSubscription()

    async def publish(self, record: CaseEventRecord) -> None:
        return None

    async def ping(self) -> bool:
        return True
