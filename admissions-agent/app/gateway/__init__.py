"""Message gateway package: webhooks, deduplication, debouncing, locks, and rate limits."""

from app.gateway.debounce import MessageDebouncer, get_debouncer
from app.gateway.dedup import MessageDeduplicator, get_deduplicator
from app.gateway.locks import ConversationLockManager, get_lock_manager
from app.gateway.rate_limit import (
    RateLimitResult,
    SlidingWindowRateLimiter,
    get_contact_rate_limiter,
    get_widget_rate_limiter,
)

__all__ = [
    "ConversationLockManager",
    "MessageDebouncer",
    "MessageDeduplicator",
    "RateLimitResult",
    "SlidingWindowRateLimiter",
    "get_contact_rate_limiter",
    "get_debouncer",
    "get_deduplicator",
    "get_lock_manager",
    "get_widget_rate_limiter",
]
