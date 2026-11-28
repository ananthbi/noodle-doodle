"""Anonymous rate limiting behind Fly's proxy, the session-create budget, and the Redis limiter."""

from __future__ import annotations

import fakeredis
import httpx
import pytest

from onboardkit_api.app import create_app
from onboardkit_api.ratelimit import InMemoryRateLimiter, RedisRateLimiter, client_address
from onboardkit_api.testing import idem, make_test_deps
from onboardkit_core.settings import Settings

PROXY_PEER = ("172.16.5.2", 4433)  # what the TCP peer looks like behind fly-proxy


def _on_fly_settings() -> Settings:
    return Settings(
        env="sandbox",
        fly_app_name="onboardkit-sandbox-api",
        vault_internal_secret="v" * 40,  # type: ignore[arg-type]
        session_jwt_secret="s" * 40,  # type: ignore[arg-type]
    )


def test_client_address_trusts_fly_header_only_on_fly() -> None:
    hdrs = {"fly-client-ip": "203.0.113.7"}
    assert client_address(PROXY_PEER, hdrs, trust_fly_client_ip=True) == "203.0.113.7"
    # Off Fly the header is attacker-controlled: ignored.
    assert client_address(PROXY_PEER, hdrs, trust_fly_client_ip=False) == "172.16.5.2"
    assert client_address(PROXY_PEER, {}, trust_fly_client_ip=True) == "172.16.5.2"
    assert client_address(None, {"fly-client-ip": "junk"}, trust_fly_client_ip=True) == "unknown"
    v6a = client_address(None, {"fly-client-ip": "2001:db8:1:2::1"}, trust_fly_client_ip=True)
    v6b = client_address(None, {"fly-client-ip": "2001:db8:1:2:ffff::9"}, trust_fly_client_ip=True)
    assert v6a == v6b == "2001:db8:1:2::/64"
    assert client_address(("::ffff:198.51.100.4", 1), {}, trust_fly_client_ip=False) == (
        "198.51.100.4"
    )


async def test_one_noisy_client_behind_fly_proxy_does_not_block_others() -> None:
    deps = make_test_deps(
        settings=_on_fly_settings(),
        rate_limiter=InMemoryRateLimiter(limit=2, clock=lambda: 1000.0),
    )
    deps.dev_oidc = None  # dev OIDC is refused outside local/test
    app = create_app(deps)
    transport = httpx.ASGITransport(app=app, client=PROXY_PEER)
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as c:
        noisy = {"Fly-Client-IP": "203.0.113.7"}
        codes = [
            (await c.post("/v1/sessions", headers={**idem(), **noisy})).status_code
            for _ in range(3)
        ]
        other = await c.post("/v1/sessions", headers={**idem(), "Fly-Client-IP": "198.51.100.9"})
    assert codes == [201, 201, 429]
    assert other.status_code == 201


async def test_spoofed_fly_header_is_ignored_off_fly() -> None:
    deps = make_test_deps(rate_limiter=InMemoryRateLimiter(limit=2, clock=lambda: 1000.0))
    app = create_app(deps)
    transport = httpx.ASGITransport(app=app, client=("198.51.100.20", 1234))
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as c:
        codes = [
            (
                await c.post("/v1/sessions", headers={**idem(), "Fly-Client-IP": f"203.0.113.{i}"})
            ).status_code
            for i in range(3)
        ]
    assert codes == [201, 201, 429]


async def test_session_create_has_its_own_tighter_budget() -> None:
    deps = make_test_deps(
        rate_limiter=InMemoryRateLimiter(limit=100, clock=lambda: 1000.0),
        session_rate_limiter=InMemoryRateLimiter(limit=1, clock=lambda: 1000.0),
    )
    app = create_app(deps)
    transport = httpx.ASGITransport(app=app, client=("198.51.100.30", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as c:
        first = await c.post("/v1/sessions", headers=idem())
        second = await c.post("/v1/sessions", headers=idem())
    assert first.status_code == 201
    assert second.status_code == 429
    assert second.json()["code"] == "rate_limited"


async def test_redis_limiter_is_shared_across_instances() -> None:
    redis = fakeredis.FakeAsyncRedis()
    a = RedisRateLimiter(redis, 2, prefix="t", clock=lambda: 1000.0)
    b = RedisRateLimiter(redis, 2, prefix="t", clock=lambda: 1000.0)
    assert (await a.hit("ip:1")).allowed
    assert (await b.hit("ip:1")).allowed
    denied = await a.hit("ip:1")
    assert not denied.allowed
    assert denied.reset_s >= 1
    assert (await b.hit("ip:2")).allowed
    later = RedisRateLimiter(redis, 2, prefix="t", clock=lambda: 1061.0)
    assert (await later.hit("ip:1")).allowed  # next window


class _DownRedis:
    async def incr(self, key: str) -> int:
        raise ConnectionError("redis down")


@pytest.mark.parametrize("limit", [1])
async def test_redis_limiter_falls_back_to_local_when_redis_is_down(limit: int) -> None:
    lim = RedisRateLimiter(
        _DownRedis(),
        limit,
        prefix="t",
        fallback=InMemoryRateLimiter(limit, clock=lambda: 5.0),
    )
    assert (await lim.hit("k")).allowed
    assert not (await lim.hit("k")).allowed
