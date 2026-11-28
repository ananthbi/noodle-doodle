"""RedisEventBus against fakeredis, and graceful degradation when Redis is unavailable."""

from __future__ import annotations

from datetime import UTC, datetime

import fakeredis
from redis.asyncio import Redis

from onboardkit_api.eventbus import PollingEventBus, RedisEventBus
from onboardkit_core.case_events import CaseEventRecord


def record(seq: int) -> CaseEventRecord:
    return CaseEventRecord(
        "ten_default", "case_1", seq, f"evt_{seq}", "case.live", {}, datetime.now(UTC)
    )


async def test_publish_and_receive_seq() -> None:
    bus = RedisEventBus(fakeredis.FakeAsyncRedis())
    async with bus.subscribe("case_1") as sub:
        await bus.publish(record(7))
        assert await sub.next_seq(1.0) == 7
        assert await sub.next_seq(0.01) is None
    assert await bus.ping()


async def test_unreachable_redis_degrades_to_polling() -> None:
    redis = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    bus = RedisEventBus(redis)
    async with bus.subscribe("case_1") as sub:
        assert await sub.next_seq(0.01) is None  # polling subscription: no crash
    await redis.aclose()


async def test_polling_bus() -> None:
    bus = PollingEventBus()
    async with bus.subscribe("case_1") as sub:
        assert await sub.next_seq(0.01) is None
    await bus.publish(record(1))
    assert await bus.ping()
