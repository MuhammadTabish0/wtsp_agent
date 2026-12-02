"""Optional self-hosted Chatwoot CE REST client ($0 self-hosted inbox adapter)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.channels.base import format_numbered_options
from app.config import get_settings

logger = logging.getLogger(__name__)


class ChatwootClient:
    """REST client for optional self-hosted Chatwoot Community Edition."""

    channel_name: str = "chatwoot"

    def __init__(
        self,
        base_url: str | None = None,
        bot_token: str | None = None,
        account_id: int | None = None,
    ) -> None:
        settings = get_settings()
        self.base_url = (base_url if base_url is not None else settings.CHATWOOT_URL).rstrip("/")
        self.bot_token = bot_token if bot_token is not None else settings.CHATWOOT_BOT_TOKEN
        self.account_id = account_id if account_id is not None else settings.CHATWOOT_ACCOUNT_ID

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url and self.bot_token)

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "api_access_token": self.bot_token,
        }

    def _messages_url(self, conversation_external_id: str | int) -> str:
        return (
            f"{self.base_url}/api/v1/accounts/{self.account_id}"
            f"/conversations/{conversation_external_id}/messages"
        )

    async def send_text(
        self,
        recipient_id: str,
        text: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Post an outgoing message to a Chatwoot conversation."""
        if not self.is_configured:
            return {"ok": False, "skipped": True, "reason": "Chatwoot not configured"}

        payload: dict[str, Any] = {
            "content": text,
            "message_type": "outgoing",
            "private": False,
        }
        if kwargs.get("content_type"):
            payload["content_type"] = kwargs["content_type"]
        if kwargs.get("content_attributes"):
            payload["content_attributes"] = kwargs["content_attributes"]

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    self._messages_url(recipient_id),
                    json=payload,
                    headers=self._headers(),
                )
                resp.raise_for_status()
                return {"ok": True, "provider": "chatwoot", "response": resp.json()}
        except Exception as exc:
            logger.warning("Chatwoot send_text failed for %s: %s", recipient_id, exc)
            return {"ok": False, "provider": "chatwoot", "error": str(exc)}

    async def send_buttons_or_numbered(
        self,
        recipient_id: str,
        text: str,
        options: list[str],
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Send Chatwoot ``input_select`` cards when supported, with numbered text fallback."""
        cleaned = [opt.strip() for opt in options if opt and opt.strip()]
        if not cleaned:
            return await self.send_text(recipient_id, text, **kwargs)

        if kwargs.get("use_input_select", False):
            items = [{"title": opt, "value": opt} for opt in cleaned]
            return await self.send_text(
                recipient_id,
                text,
                content_type="input_select",
                content_attributes={"items": items},
            )

        return await self.send_text(
            recipient_id,
            format_numbered_options(text, cleaned),
            **kwargs,
        )

    async def send_private_note(
        self,
        conversation_external_id: str,
        note: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Post a private staff-only note in Chatwoot (used for handoff summaries)."""
        if not self.is_configured:
            return {"ok": False, "skipped": True, "reason": "Chatwoot not configured"}

        payload = {
            "content": note,
            "message_type": "outgoing",
            "private": True,
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    self._messages_url(conversation_external_id),
                    json=payload,
                    headers=self._headers(),
                )
                resp.raise_for_status()
                return {"ok": True, "provider": "chatwoot", "response": resp.json()}
        except Exception as exc:
            logger.warning(
                "Chatwoot send_private_note failed for %s: %s", conversation_external_id, exc
            )
            return {"ok": False, "provider": "chatwoot", "error": str(exc)}

    async def toggle_status(
        self,
        conversation_external_id: str | int,
        status: str = "open",
    ) -> dict[str, Any]:
        """Toggle Chatwoot conversation status (``open`` for staff handoff, ``resolved``/``pending``)."""
        if not self.is_configured:
            return {"ok": False, "skipped": True, "reason": "Chatwoot not configured"}

        url = (
            f"{self.base_url}/api/v1/accounts/{self.account_id}"
            f"/conversations/{conversation_external_id}/toggle_status"
        )
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, json={"status": status}, headers=self._headers())
                resp.raise_for_status()
                return {"ok": True, "provider": "chatwoot", "response": resp.json()}
        except Exception as exc:
            logger.warning(
                "Chatwoot toggle_status failed for %s: %s", conversation_external_id, exc
            )
            return {"ok": False, "provider": "chatwoot", "error": str(exc)}


_default_chatwoot_client: ChatwootClient | None = None


def get_chatwoot_client() -> ChatwootClient:
    global _default_chatwoot_client
    if _default_chatwoot_client is None:
        _default_chatwoot_client = ChatwootClient()
    return _default_chatwoot_client
