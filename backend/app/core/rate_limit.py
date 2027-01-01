"""Per-client sliding-window rate limiting with a Redis store and an in-process fallback."""

import math
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.core.config import settings
from app.core.logging import logger

# After a Redis failure the in-memory limiter is used for this long before Redis is tried again.
REDIS_RETRY_AFTER_SECONDS = 30.0
_MEMORY_SWEEP_THRESHOLD = 10_000


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    retry_after: int = 0


class InMemorySlidingWindow:
    """Sliding-window log kept in process memory. Single event loop, so no locking is needed."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}

    def clear(self) -> None:
        self._hits.clear()

    def hit(self, key: str, limit: int, window_seconds: int) -> RateLimitDecision:
        now = self._clock()
        cutoff = now - window_seconds
        if len(self._hits) > _MEMORY_SWEEP_THRESHOLD:
            self._sweep(cutoff)
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= limit:
            # A rejected request is not recorded, so the window frees up as soon as the oldest hit ages out.
            return RateLimitDecision(False, max(1, math.ceil(hits[0] + window_seconds - now)))
        hits.append(now)
        return RateLimitDecision(True)

    def _sweep(self, cutoff: float) -> None:
        for key in [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]:
            del self._hits[key]


class RedisSlidingWindow:
    """Sliding-window log in a Redis sorted set, shared by every API replica."""

    def __init__(self, url: str, clock: Callable[[], float] = time.time) -> None:
        self._url = url
        self._clock = clock
        self._client: Any = None

    def _redis(self) -> Any:
        if self._client is None:
            from redis.asyncio import from_url

            self._client = from_url(self._url, socket_connect_timeout=0.25, socket_timeout=0.25)
        return self._client

    async def hit(self, key: str, limit: int, window_seconds: int) -> RateLimitDecision:
        now = self._clock()
        member = f"{now:.6f}:{uuid.uuid4().hex}"
        redis_key = f"recongrid:ratelimit:{key}"
        pipe = self._redis().pipeline(transaction=True)
        pipe.zremrangebyscore(redis_key, 0, now - window_seconds)
        pipe.zadd(redis_key, {member: now})
        pipe.zcard(redis_key)
        pipe.zrange(redis_key, 0, 0, withscores=True)
        pipe.expire(redis_key, window_seconds + 1)
        _, _, count, oldest, _ = await pipe.execute()
        if count <= limit:
            return RateLimitDecision(True)
        await self._redis().zrem(redis_key, member)
        oldest_score = float(oldest[0][1]) if oldest else now
        return RateLimitDecision(False, max(1, math.ceil(oldest_score + window_seconds - now)))


class RateLimiter:
    """Uses Redis when configured and reachable, otherwise the in-memory window."""

    def __init__(self) -> None:
        self.memory = InMemorySlidingWindow()
        self._redis: RedisSlidingWindow | None = None
        self._redis_url = ""
        self._redis_down_until = 0.0

    def reset(self) -> None:
        self.memory.clear()
        self._redis = None
        self._redis_down_until = 0.0

    def _use_redis(self) -> bool:
        backend = settings.RATE_LIMIT_BACKEND
        if backend == "memory" or not settings.REDIS_URL:
            return False
        return backend == "redis" or settings.ENV == "production"

    async def hit(self, key: str, limit: int, window_seconds: int) -> RateLimitDecision:
        if self._use_redis() and time.monotonic() >= self._redis_down_until:
            if self._redis is None or self._redis_url != settings.REDIS_URL:
                self._redis, self._redis_url = RedisSlidingWindow(settings.REDIS_URL), settings.REDIS_URL
            try:
                return await self._redis.hit(key, limit, window_seconds)
            except Exception as exc:  # Redis down, timeout, or redis package missing: limit locally instead
                self._redis_down_until = time.monotonic() + REDIS_RETRY_AFTER_SECONDS
                logger.warning("rate_limit_redis_unavailable_using_memory", error=str(exc))
        return self.memory.hit(key, limit, window_seconds)


rate_limiter = RateLimiter()
