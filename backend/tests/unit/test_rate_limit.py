"""Unit tests for the sliding-window rate limiter stores."""

import pytest

from app.core.config import settings
from app.core.rate_limit import InMemorySlidingWindow, RateLimiter, RedisSlidingWindow


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_memory_window_allows_up_to_limit_then_rejects_with_retry_after():
    clock = FakeClock()
    window = InMemorySlidingWindow(clock)

    assert [window.hit("k", 3, 60).allowed for _ in range(3)] == [True, True, True]
    clock.now += 10
    blocked = window.hit("k", 3, 60)

    assert blocked.allowed is False
    assert blocked.retry_after == 50


def test_memory_window_is_sliding_not_fixed():
    clock = FakeClock()
    window = InMemorySlidingWindow(clock)
    window.hit("k", 2, 60)  # t=0
    clock.now += 30
    window.hit("k", 2, 60)  # t=30
    clock.now += 31  # t=61: first hit aged out, second has not

    assert window.hit("k", 2, 60).allowed is True
    assert window.hit("k", 2, 60).allowed is False


def test_memory_window_resets_after_the_window():
    clock = FakeClock()
    window = InMemorySlidingWindow(clock)
    for _ in range(2):
        window.hit("k", 2, 60)
    assert window.hit("k", 2, 60).allowed is False

    clock.now += 60

    assert window.hit("k", 2, 60).allowed is True


def test_rejected_requests_do_not_extend_the_block():
    clock = FakeClock()
    window = InMemorySlidingWindow(clock)
    window.hit("k", 1, 60)
    for _ in range(20):
        clock.now += 1
        assert window.hit("k", 1, 60).allowed is False

    clock.now = 1060.0

    assert window.hit("k", 1, 60).allowed is True


def test_keys_are_counted_independently():
    window = InMemorySlidingWindow(FakeClock())
    assert window.hit("a", 1, 60).allowed is True
    assert window.hit("a", 1, 60).allowed is False
    assert window.hit("b", 1, 60).allowed is True


def test_retry_after_is_at_least_one_second():
    clock = FakeClock()
    window = InMemorySlidingWindow(clock)
    window.hit("k", 1, 60)
    clock.now += 59.9

    assert window.hit("k", 1, 60).retry_after == 1


class FakeRedisPipeline:
    def __init__(self, store: dict[str, dict[str, float]]) -> None:
        self.store = store
        self.ops: list[tuple] = []

    def zremrangebyscore(self, key, low, high):
        self.ops.append(("zremrangebyscore", key, low, high))

    def zadd(self, key, mapping):
        self.ops.append(("zadd", key, mapping))

    def zcard(self, key):
        self.ops.append(("zcard", key))

    def zrange(self, key, start, end, withscores=False):
        self.ops.append(("zrange", key))

    def expire(self, key, seconds):
        self.ops.append(("expire", key, seconds))

    async def execute(self):
        out = []
        for op in self.ops:
            zset = self.store.setdefault(op[1], {})
            if op[0] == "zremrangebyscore":
                for member in [m for m, s in zset.items() if op[2] <= s <= op[3]]:
                    del zset[member]
                out.append(0)
            elif op[0] == "zadd":
                zset.update(op[2])
                out.append(len(op[2]))
            elif op[0] == "zcard":
                out.append(len(zset))
            elif op[0] == "zrange":
                out.append(sorted(((m, s) for m, s in zset.items()), key=lambda i: i[1])[:1])
            else:
                out.append(True)
        return out


class FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, dict[str, float]] = {}

    def pipeline(self, transaction=True):
        return FakeRedisPipeline(self.store)

    async def zrem(self, key, member):
        self.store[key].pop(member, None)


async def test_redis_window_counts_and_rejects_without_keeping_rejected_hits():
    clock = FakeClock()
    redis = RedisSlidingWindow("redis://unused", clock)
    redis._client = FakeRedis()

    assert [(await redis.hit("k", 2, 60)).allowed for _ in range(2)] == [True, True]
    clock.now += 5
    blocked = await redis.hit("k", 2, 60)

    assert blocked.allowed is False
    assert blocked.retry_after == 55
    assert len(redis._client.store["recongrid:ratelimit:k"]) == 2

    clock.now += 56

    assert (await redis.hit("k", 2, 60)).allowed is True


async def test_limiter_uses_memory_outside_production(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(settings, "RATE_LIMIT_BACKEND", "auto")
    limiter = RateLimiter()

    assert (await limiter.hit("k", 1, 60)).allowed is True
    assert (await limiter.hit("k", 1, 60)).allowed is False
    assert limiter._redis is None


async def test_limiter_uses_redis_in_production_and_falls_back_when_it_fails(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "RATE_LIMIT_BACKEND", "auto")
    monkeypatch.setattr(settings, "REDIS_URL", "redis://unused")
    calls = []

    async def broken_hit(self, key, limit, window_seconds):
        calls.append(key)
        raise ConnectionError("redis down")

    monkeypatch.setattr(RedisSlidingWindow, "hit", broken_hit)
    limiter = RateLimiter()

    assert (await limiter.hit("k", 1, 60)).allowed is True
    assert (await limiter.hit("k", 1, 60)).allowed is False  # still limited, from memory
    assert len(calls) == 1  # Redis is not retried on every request while it is down


async def test_limiter_prefers_redis_when_healthy(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "RATE_LIMIT_BACKEND", "auto")
    monkeypatch.setattr(settings, "REDIS_URL", "redis://unused")
    fake = FakeRedis()
    monkeypatch.setattr(RedisSlidingWindow, "_redis", lambda self: fake)
    limiter = RateLimiter()

    assert (await limiter.hit("k", 1, 60)).allowed is True
    assert (await limiter.hit("k", 1, 60)).allowed is False
    assert limiter.memory._hits == {}
    assert "recongrid:ratelimit:k" in fake.store


@pytest.mark.parametrize("backend", ["memory"])
async def test_memory_backend_ignores_redis_even_in_production(monkeypatch, backend):
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "RATE_LIMIT_BACKEND", backend)
    limiter = RateLimiter()

    assert (await limiter.hit("k", 1, 60)).allowed is True
    assert limiter._redis is None
