"""Channel adapter protocol and shared formatting helpers."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ChannelAdapter(Protocol):
    """Unified zero-cost messaging channel protocol (WAHA, Web Widget, Chatwoot CE)."""

    channel_name: str

    async def send_text(
        self,
        recipient_id: str,
        text: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Send a plain text message to a student."""
        ...

    async def send_buttons_or_numbered(
        self,
        recipient_id: str,
        text: str,
        options: list[str],
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Send interactive buttons where supported, or clean numbered options otherwise."""
        ...

    async def send_private_note(
        self,
        conversation_external_id: str,
        note: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Record an internal staff-only note (e.g., AI handoff summary)."""
        ...


def format_numbered_options(text: str, options: list[str]) -> str:
    """Append numbered quick-reply choices to *text* for channels without native buttons."""
    cleaned = [opt.strip() for opt in options if opt and opt.strip()]
    if not cleaned:
        return text
    numbered = "\n".join(f"{idx}. {opt}" for idx, opt in enumerate(cleaned, start=1))
    if not text:
        return numbered
    return f"{text.rstrip()}\n\n{numbered}"
