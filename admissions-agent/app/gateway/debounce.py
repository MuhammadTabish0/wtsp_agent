"""Message debouncer that merges rapid follow-on messages into a single turn."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

FlushCallback = Callable[[str, str, list[dict[str, Any]]], Awaitable[Any]]


@dataclass
class _ConversationBuffer:
    messages: list[str] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    timer_task: asyncio.Task[Any] | None = None
    callback: FlushCallback | None = None


class MessageDebouncer:
    """Groups rapid follow-on messages from the same conversation into ONE combined turn.

    When *debounce_seconds* > 0, incoming messages for the same ``conversation_id``
    are buffered and the flush timer resets on each new message until the quiet
    window elapses. When *debounce_seconds* <= 0, the callback is invoked
    immediately without waiting (handy for fast unit tests).
    """

    def __init__(
        self,
        debounce_seconds: float = 3.0,
        max_batch_size: int = 10,
    ) -> None:
        self.debounce_seconds = debounce_seconds
        self.max_batch_size = max_batch_size
        self._buffers: dict[str, _ConversationBuffer] = {}
        self._active_flushes: set[asyncio.Task[Any]] = set()
        self._idle_events: dict[str, asyncio.Event] = {}

    def _get_idle_event(self, conversation_id: str) -> asyncio.Event:
        ev = self._idle_events.get(conversation_id)
        if ev is None:
            ev = asyncio.Event()
            ev.set()
            self._idle_events[conversation_id] = ev
        return ev

    async def enqueue(
        self,
        conversation_id: str,
        text: str,
        callback: FlushCallback,
        metadata: dict[str, Any] | None = None,
        debounce_seconds: float | None = None,
    ) -> asyncio.Task[Any] | None:
        """Buffer a message and schedule (or immediately run) the combined flush."""
        conv_key = str(conversation_id)
        delay = self.debounce_seconds if debounce_seconds is None else debounce_seconds
        item = dict(metadata or {})
        item.setdefault("text", text)

        if delay <= 0:
            await callback(conv_key, text, [item])
            return None

        ev = self._get_idle_event(conv_key)
        ev.clear()

        buf = self._buffers.get(conv_key)
        if buf is None:
            buf = _ConversationBuffer()
            self._buffers[conv_key] = buf

        buf.messages.append(text)
        buf.items.append(item)
        buf.callback = callback

        if buf.timer_task is not None and not buf.timer_task.done():
            buf.timer_task.cancel()

        if len(buf.messages) >= self.max_batch_size:
            task = asyncio.create_task(self._run_flush(conv_key, delay=0.0))
        else:
            task = asyncio.create_task(self._run_flush(conv_key, delay=delay))

        buf.timer_task = task
        self._active_flushes.add(task)
        task.add_done_callback(self._active_flushes.discard)
        return task

    async def _run_flush(self, conv_key: str, delay: float) -> Any:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return None

        buf = self._buffers.pop(conv_key, None)
        if buf is None or not buf.messages or buf.callback is None:
            self._mark_idle_if_empty(conv_key)
            return None

        combined_text = "\n".join(m.strip() for m in buf.messages if m and m.strip())
        items = list(buf.items)
        cb = buf.callback

        try:
            return await cb(conv_key, combined_text, items)
        except Exception:
            logger.exception("Error while flushing debounced batch for %s", conv_key)
            raise
        finally:
            self._mark_idle_if_empty(conv_key)

    def _mark_idle_if_empty(self, conv_key: str) -> None:
        if conv_key not in self._buffers:
            ev = self._idle_events.get(conv_key)
            if ev is not None:
                ev.set()

    async def flush_now(self, conversation_id: str) -> Any:
        """Immediately flush any pending buffered messages for *conversation_id*."""
        conv_key = str(conversation_id)
        buf = self._buffers.get(conv_key)
        if buf is None:
            return None
        if buf.timer_task is not None and not buf.timer_task.done():
            buf.timer_task.cancel()
        return await self._run_flush(conv_key, delay=0.0)

    async def wait_for_idle(
        self,
        conversation_id: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        """Wait until pending debounce timers and flush callbacks finish."""
        if conversation_id is not None:
            ev = self._idle_events.get(str(conversation_id))
            if ev is not None:
                await asyncio.wait_for(ev.wait(), timeout=timeout)
            return

        if self._active_flushes:
            pending = list(self._active_flushes)
            await asyncio.wait_for(
                asyncio.gather(*pending, return_exceptions=True),
                timeout=timeout,
            )

    def clear(self) -> None:
        """Cancel pending timers and reset buffers (useful in tests)."""
        for buf in self._buffers.values():
            if buf.timer_task is not None and not buf.timer_task.done():
                buf.timer_task.cancel()
        self._buffers.clear()
        for ev in self._idle_events.values():
            ev.set()
        self._idle_events.clear()


_default_debouncer: MessageDebouncer | None = None


def get_debouncer(debounce_seconds: float | None = None) -> MessageDebouncer:
    global _default_debouncer
    if _default_debouncer is None:
        _default_debouncer = MessageDebouncer(
            debounce_seconds=3.0 if debounce_seconds is None else debounce_seconds
        )
    elif debounce_seconds is not None:
        _default_debouncer.debounce_seconds = debounce_seconds
    return _default_debouncer
