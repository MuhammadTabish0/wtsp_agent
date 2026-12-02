"""Message deduplication by external_id with Redis + in-memory fallback."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)


class MessageDeduplicator:
    """Prevents duplicate webhook deliveries from triggering multiple replies.

    Uses Redis ``SET NX EX`` when a Redis client is available and reachable,
    automatically falling back to an in-memory TTL store for tests and local
    deployments without Redis.
    """

    def __init__(
        self,
        redis_client: Any | None = None,
        ttl_seconds: int = 86400,
        key_prefix: str = "admissions:dedup:",
    ) -> None:
        self._redis = redis_client
        self.ttl_seconds = ttl_seconds
        self.key_prefix = key_prefix
        self._memory: dict[str, float] = {}
        self._lock = asyncio.Lock()

    def set_redis(self, redis_client: Any | None) -> None:
        self._redis = redis_client

    def _evict_expired(self, now: float) -> None:
        if len(self._memory) < 1024:
            return
        expired = [k for k, exp in self._memory.items() if exp <= now]
        for k in expired:
            self._memory.pop(k, None)

    async def is_duplicate(self, external_id: str | None) -> bool:
        """Return True if *external_id* was already seen; otherwise record it and return False."""
        if not external_id:
            return False

        key = f"{self.key_prefix}{external_id}"

        if self._redis is not None:
            try:
                was_set = await self._redis.set(key, "1", ex=self.ttl_seconds, nx=True)
                return not bool(was_set)
            except Exception as exc:
                logger.warning("Redis dedup unavailable, falling back to memory: %s", exc)

        async with self._lock:
            now = time.monotonic()
            self._evict_expired(now)
            expiry = self._memory.get(key)
            if expiry is not None and expiry > now:
                return True
            self._memory[key] = now + self.ttl_seconds
            return False

    async def mark_seen(self, external_id: str) -> None:
        """Explicitly record an external_id as seen."""
        await self.is_duplicate(external_id)

    def clear(self) -> None:
        """Clear the in-memory store (useful in unit tests)."""
        self._memory.clear()


_default_deduplicator: MessageDeduplicator | None = None


def get_deduplicator() -> MessageDeduplicator:
    global _default_deduplicator
    if _default_deduplicator is None:
        _default_deduplicator = MessageDeduplicator()
    return _default_deduplicator
