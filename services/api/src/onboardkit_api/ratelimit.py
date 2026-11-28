"""Per-principal rate limiting hook (standards §5): 429 + Retry-After + RateLimit headers.

`InMemoryRateLimiter` is a fixed-window counter for a single process (local/test, and the fallback);
`RedisRateLimiter` shares the window across api instances (production wiring).
"""

from __future__ import annotations

import ipaddress
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class RateDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_s: int


class RateLimiter(Protocol):
    async def hit(self, key: str) -> RateDecision: ...


class NoopRateLimiter:
    async def hit(self, key: str) -> RateDecision:
        return RateDecision(True, 0, 0, 0)


class InMemoryRateLimiter:
    def __init__(
        self,
        limit: int,
        window_s: int = 60,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = 100_000,
    ) -> None:
        self._limit = limit
        self._window = window_s
        self._clock = clock
        self._max_keys = max_keys
        self._counts: dict[tuple[str, int], int] = {}

    async def hit(self, key: str) -> RateDecision:
        now = self._clock()
        window = int(now // self._window)
        if len(self._counts) > self._max_keys:
            self._counts = {k: v for k, v in self._counts.items() if k[1] == window}
        count = self._counts.get((key, window), 0) + 1
        self._counts[(key, window)] = count
        reset = max(1, math.ceil((window + 1) * self._window - now))
        return RateDecision(
            allowed=count <= self._limit,
            limit=self._limit,
            remaining=max(0, self._limit - count),
            reset_s=reset,
        )


def rate_limit_headers(decision: RateDecision, window_s: int = 60) -> dict[str, str]:
    if decision.limit <= 0:
        return {}
    headers = {
        "RateLimit-Policy": f"{decision.limit};w={window_s}",
        "RateLimit": f"limit={decision.limit}, remaining={decision.remaining}, "
        f"reset={decision.reset_s}",
    }
    if not decision.allowed:
        headers["Retry-After"] = str(decision.reset_s)
    return headers


class RedisRateLimiter:
    """Fixed-window counter in Redis, shared by every api instance (standards §5).

    One `INCR` + first-hit `EXPIRE` per request. If Redis is unreachable the decision falls back
    to the process-local limiter, so a Redis outage degrades to per-instance limits rather than to
    no limit (or to an outage of the public API).
    """

    def __init__(
        self,
        redis: Any,
        limit: int,
        *,
        prefix: str,
        window_s: int = 60,
        fallback: RateLimiter | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._redis = redis
        self._limit = limit
        self._prefix = prefix
        self._window = window_s
        self._fallback = fallback or InMemoryRateLimiter(limit, window_s)
        self._clock = clock

    async def hit(self, key: str) -> RateDecision:
        now = self._clock()
        window = int(now // self._window)
        redis_key = f"onboardkit:rl:{self._prefix}:{window}:{key}"
        try:
            count = int(await self._redis.incr(redis_key))
            if count == 1:
                await self._redis.expire(redis_key, self._window + 1)
        except Exception:
            return await self._fallback.hit(key)
        reset = max(1, math.ceil((window + 1) * self._window - now))
        return RateDecision(
            allowed=count <= self._limit,
            limit=self._limit,
            remaining=max(0, self._limit - count),
            reset_s=reset,
        )


FLY_CLIENT_IP_HEADER = "fly-client-ip"


def client_address(
    peer: tuple[str, int] | list[Any] | None,
    headers: Mapping[str, str],
    *,
    trust_fly_client_ip: bool,
) -> str:
    """The address an anonymous caller is rate limited by.

    On Fly every request reaches the machine through fly-proxy, so the TCP peer is the proxy and
    would put all anonymous callers in one bucket. There, and only there, the proxy-set
    `Fly-Client-IP` header is trusted. Elsewhere the header is ignored (it would be spoofable).
    IPv6 addresses are bucketed by /64, since one subscriber typically controls a whole /64.
    """
    raw: str | None = None
    if trust_fly_client_ip:
        raw = headers.get(FLY_CLIENT_IP_HEADER, "").strip() or None
    if raw is None and peer:
        raw = str(peer[0])
    if raw is None:
        return "unknown"
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return "unknown"
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)
