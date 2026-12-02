"""Per-contact and website widget sliding-window rate limiter."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after_seconds: float = 0.0


class SlidingWindowRateLimiter:
    """Sliding-window rate limiter with Redis ZSET + in-memory fallback.

    Protects both WhatsApp contacts and the public website chat widget against
    spam, flooding, and automated abuse.
    """

    def __init__(
        self,
        redis_client: Any | None = None,
        max_requests: int = 20,
        window_seconds: int = 60,
        key_prefix: str = "admissions:rl:",
    ) -> None:
        self._redis = redis_client
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.key_prefix = key_prefix
        self._windows: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    def set_redis(self, redis_client: Any | None) -> None:
        self._redis = redis_client

    async def check(
        self,
        identifier: str,
        max_requests: int | None = None,
        window_seconds: int | None = None,
    ) -> RateLimitResult:
        """Record a request for *identifier* and return whether it is allowed."""
        limit = max_requests if max_requests is not None else self.max_requests
        window = window_seconds if window_seconds is not None else self.window_seconds
        key = f"{self.key_prefix}{identifier}"
        now = time.time()
        cutoff = now - window

        if self._redis is not None:
            try:
                pipe = self._redis.pipeline()
                pipe.zremrangebyscore(key, 0, cutoff)
                pipe.zcard(key)
                _, current_count = await pipe.execute()
                if int(current_count) >= limit:
                    oldest = await self._redis.zrange(key, 0, 0, withscores=True)
                    retry_after = (
                        max(1.0, (oldest[0][1] + window) - now) if oldest else float(window)
                    )
                    return RateLimitResult(
                        allowed=False, remaining=0, retry_after_seconds=retry_after
                    )

                member = f"{now}:{time.monotonic_ns()}"
                pipe2 = self._redis.pipeline()
                pipe2.zadd(key, {member: now})
                pipe2.expire(key, window + 5)
                await pipe2.execute()
                return RateLimitResult(
                    allowed=True,
                    remaining=max(0, limit - int(current_count) - 1),
                    retry_after_seconds=0.0,
                )
            except Exception as exc:
                logger.warning("Redis rate limiter unavailable, falling back to memory: %s", exc)

        async with self._lock:
            dq = self._windows.get(key)
            if dq is None:
                dq = deque()
                self._windows[key] = dq

            while dq and dq[0] <= cutoff:
                dq.popleft()

            if len(dq) >= limit:
                retry_after = max(0.5, (dq[0] + window) - now)
                return RateLimitResult(
                    allowed=False, remaining=0, retry_after_seconds=retry_after
                )

            dq.append(now)
            return RateLimitResult(
                allowed=True,
                remaining=max(0, limit - len(dq)),
                retry_after_seconds=0.0,
            )

    def clear(self) -> None:
        """Reset all in-memory counters (useful in tests)."""
        self._windows.clear()


_contact_limiter: SlidingWindowRateLimiter | None = None
_widget_limiter: SlidingWindowRateLimiter | None = None


def get_contact_rate_limiter() -> SlidingWindowRateLimiter:
    global _contact_limiter
    if _contact_limiter is None:
        _contact_limiter = SlidingWindowRateLimiter(
            max_requests=20, window_seconds=60, key_prefix="admissions:rl:contact:"
        )
    return _contact_limiter


def get_widget_rate_limiter() -> SlidingWindowRateLimiter:
    global _widget_limiter
    if _widget_limiter is None:
        _widget_limiter = SlidingWindowRateLimiter(
            max_requests=30, window_seconds=60, key_prefix="admissions:rl:widget:"
        )
    return _widget_limiter
