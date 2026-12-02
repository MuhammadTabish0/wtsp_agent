"""Per-conversation distributed lock with Redis + asyncio in-memory fallback."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

logger = logging.getLogger(__name__)

_RELEASE_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


class ConversationLockManager:
    """Ensures at most one active processing job runs per conversation at a time."""

    def __init__(
        self,
        redis_client: Any | None = None,
        lock_ttl_seconds: int = 60,
        key_prefix: str = "admissions:conv_lock:",
    ) -> None:
        self._redis = redis_client
        self.lock_ttl_seconds = lock_ttl_seconds
        self.key_prefix = key_prefix
        self._local_locks: dict[str, asyncio.Lock] = {}

    def set_redis(self, redis_client: Any | None) -> None:
        self._redis = redis_client

    def _get_local_lock(self, conversation_id: str) -> asyncio.Lock:
        lock = self._local_locks.get(conversation_id)
        if lock is None:
            lock = asyncio.Lock()
            self._local_locks[conversation_id] = lock
        return lock

    @asynccontextmanager
    async def lock(
        self,
        conversation_id: str,
        wait_timeout: float = 30.0,
        poll_interval: float = 0.05,
    ) -> AsyncIterator[None]:
        """Acquire a per-conversation lock (Redis if available, else asyncio.Lock)."""
        key = f"{self.key_prefix}{conversation_id}"
        token = uuid.uuid4().hex
        acquired_redis = False

        if self._redis is not None:
            deadline = time.monotonic() + wait_timeout
            try:
                while True:
                    ok = await self._redis.set(
                        key, token, ex=self.lock_ttl_seconds, nx=True
                    )
                    if ok:
                        acquired_redis = True
                        break
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"Timed out waiting for Redis lock on conversation {conversation_id}"
                        )
                    await asyncio.sleep(poll_interval)
            except TimeoutError:
                raise
            except Exception as exc:
                logger.warning("Redis lock unavailable, falling back to local lock: %s", exc)
                acquired_redis = False

        if acquired_redis:
            try:
                yield
            finally:
                try:
                    await self._redis.eval(_RELEASE_LUA, 1, key, token)
                except Exception as exc:
                    logger.warning("Failed to release Redis lock %s: %s", key, exc)
            return

        local_lock = self._get_local_lock(str(conversation_id))
        await asyncio.wait_for(local_lock.acquire(), timeout=wait_timeout)
        try:
            yield
        finally:
            local_lock.release()

    def clear(self) -> None:
        """Reset local locks (useful in tests)."""
        self._local_locks.clear()


_default_lock_manager: ConversationLockManager | None = None


def get_lock_manager() -> ConversationLockManager:
    global _default_lock_manager
    if _default_lock_manager is None:
        _default_lock_manager = ConversationLockManager()
    return _default_lock_manager
