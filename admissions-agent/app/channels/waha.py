"""WAHA Core (self-hosted open-source WhatsApp HTTP API) client & free Gmail SMTP OTP sender."""

from __future__ import annotations

import asyncio
import logging
import random
import smtplib
import time
from email.message import EmailMessage
from typing import Any

import httpx

from app.channels.base import format_numbered_options
from app.config import get_settings

logger = logging.getLogger(__name__)


def normalize_whatsapp_chat_id(phone_or_chat_id: str) -> str:
    """Normalize a phone number or WAHA chat ID to WAHA format (e.g., ``923001234567@c.us``)."""
    raw = phone_or_chat_id.strip()
    if "@" in raw:
        return raw
    digits = "".join(ch for ch in raw if ch.isdigit())
    if digits.startswith("0") and len(digits) == 11:
        # Pakistani local mobile format 03XXXXXXXXX -> 923XXXXXXXXX
        digits = "92" + digits[1:]
    return f"{digits}@c.us"


_PHONE_CHAT_SUFFIXES = ("@c.us", "@s.whatsapp.net")


def extract_e164_from_chat_id(chat_id: str) -> str | None:
    """Extract an E.164 phone number (+92...) from a phone-based WAHA chatId.

    Only ``...@c.us`` / ``...@s.whatsapp.net`` IDs carry a phone number. WhatsApp
    privacy IDs (``...@lid``) and any other kind return None: their digits are an
    opaque identifier, not a phone number, and must never be stored as a verified phone.
    """
    if not chat_id:
        return None
    raw = chat_id.strip()
    lowered = raw.lower()
    if "@" in raw and not lowered.endswith(_PHONE_CHAT_SUFFIXES):
        return None
    local = raw.split("@", 1)[0].split(":", 1)[0]  # drop any ":device" suffix
    digits = "".join(ch for ch in local if ch.isdigit())
    if len(digits) < 10 or len(digits) > 15:
        return None
    return f"+{digits}"


def whatsapp_target_for_contact(contact: Any) -> str | None:
    """Best WhatsApp destination for a contact.

    Prefer the WAHA chat ID the student actually wrote from (works for ``@lid``
    chats too), then fall back to a phone number.
    """
    wa_id = getattr(contact, "wa_bsuid", None)
    if wa_id and "@" in str(wa_id):
        return str(wa_id)
    phone = getattr(contact, "phone_e164", None)
    return phone or None


class WAHAClient:
    """Zero-cost self-hosted WAHA Core client with anti-ban pacing safeguards.

    Anti-ban safeguards:
    - Enforces minimum inter-message delay (jittered human-like pacing).
    - Tracks per-minute outbound send cap to avoid WhatsApp automated bans.
    - Sends ONE combined reply per turn with clean numbered options.
    """

    channel_name: str = "whatsapp"

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        session: str | None = None,
        min_pacing_seconds: float = 1.2,
        max_pacing_seconds: float = 2.8,
        max_outbound_per_minute: int = 20,
        enable_pacing: bool = True,
    ) -> None:
        settings = get_settings()
        self.base_url = (base_url if base_url is not None else settings.WAHA_URL).rstrip("/")
        self.api_key = api_key if api_key is not None else settings.WAHA_API_KEY
        self.session = session if session is not None else settings.WAHA_SESSION
        self.min_pacing_seconds = min_pacing_seconds
        self.max_pacing_seconds = max_pacing_seconds
        self.max_outbound_per_minute = max_outbound_per_minute
        self.enable_pacing = enable_pacing

        self._pace_lock = asyncio.Lock()
        self._last_sent_at: float = 0.0
        self._recent_sends: list[float] = []

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["X-Api-Key"] = self.api_key
        return headers

    async def _apply_anti_ban_pacing(self) -> None:
        if not self.enable_pacing:
            return
        async with self._pace_lock:
            now = time.monotonic()
            cutoff = now - 60.0
            self._recent_sends = [ts for ts in self._recent_sends if ts > cutoff]

            if len(self._recent_sends) >= self.max_outbound_per_minute:
                wait_for = max(0.5, (self._recent_sends[0] + 60.0) - now)
                logger.info("WAHA anti-ban cap reached; pacing for %.2fs", wait_for)
                await asyncio.sleep(min(wait_for, 5.0))
                now = time.monotonic()

            elapsed = now - self._last_sent_at
            target_gap = random.uniform(self.min_pacing_seconds, self.max_pacing_seconds)
            if self._last_sent_at > 0 and elapsed < target_gap:
                await asyncio.sleep(target_gap - elapsed)

            self._last_sent_at = time.monotonic()
            self._recent_sends.append(self._last_sent_at)

    async def send_text(
        self,
        recipient_id: str,
        text: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Send a text message through WAHA Core ``POST /api/sendText``."""
        if not self.base_url:
            logger.debug("WAHA_URL not configured; skipping WhatsApp send to %s", recipient_id)
            return {"ok": False, "skipped": True, "reason": "WAHA_URL not configured"}

        chat_id = normalize_whatsapp_chat_id(recipient_id)
        await self._apply_anti_ban_pacing()

        payload: dict[str, Any] = {
            "session": kwargs.get("session", self.session),
            "chatId": chat_id,
            "text": text,
        }
        if kwargs.get("reply_to"):
            payload["reply_to"] = kwargs["reply_to"]

        url = f"{self.base_url}/api/sendText"
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, json=payload, headers=self._headers())
                resp.raise_for_status()
                data = resp.json() if resp.content else {}
                return {"ok": True, "provider": "waha", "chat_id": chat_id, "response": data}
        except Exception as exc:
            logger.warning("WAHA send_text failed for %s: %s", chat_id, exc)
            return {"ok": False, "provider": "waha", "chat_id": chat_id, "error": str(exc)}

    async def send_buttons_or_numbered(
        self,
        recipient_id: str,
        text: str,
        options: list[str],
        **kwargs: Any,
    ) -> dict[str, Any]:
        """WAHA Core uses numbered options for maximum compatibility across WhatsApp clients."""
        formatted = format_numbered_options(text, options)
        return await self.send_text(recipient_id, formatted, **kwargs)

    async def send_private_note(
        self,
        conversation_external_id: str,
        note: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """WAHA has no native private note; private notes are stored in the built-in Staff Inbox."""
        logger.info(
            "Staff private note recorded locally for WAHA conversation %s: %s",
            conversation_external_id,
            note[:120],
        )
        return {"ok": True, "stored_locally": True}


_default_waha_client: WAHAClient | None = None


def get_waha_client() -> WAHAClient:
    global _default_waha_client
    if _default_waha_client is None:
        settings = get_settings()
        _default_waha_client = WAHAClient(
            enable_pacing=(settings.APP_ENV not in ("test", "testing"))
        )
    return _default_waha_client


async def send_whatsapp_text(phone_or_chat_id: str, text: str) -> bool:
    """Convenience helper used by tools and reminder jobs to send a WhatsApp message via WAHA."""
    client = get_waha_client()
    result = await client.send_text(phone_or_chat_id, text)
    return bool(result.get("ok"))


def _send_smtp_sync(
    host: str,
    port: int,
    user: str,
    password: str,
    sender: str,
    to_email: str,
    subject: str,
    body: str,
) -> bool:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body)

    with smtplib.SMTP(host, port, timeout=15) as smtp:
        smtp.ehlo()
        if port == 587:
            smtp.starttls()
            smtp.ehlo()
        if user and password:
            smtp.login(user, password)
        smtp.send_message(msg)
    return True


async def send_email_otp(
    to_email: str,
    code: str,
    institute_name: str | None = None,
) -> bool:
    """Send a zero-cost verification OTP email via free Gmail SMTP (App Password)."""
    settings = get_settings()
    if not settings.SMTP_HOST or not settings.SMTP_USER or not settings.SMTP_PASS:
        logger.warning(
            "SMTP credentials not configured; cannot email OTP to %s (dev fallback).",
            to_email,
        )
        return False

    inst = institute_name or settings.INSTITUTE_NAME
    sender = settings.SMTP_FROM or settings.SMTP_USER
    subject = f"{inst} — Your Verification Code: {code}"
    body = (
        f"Assalam-o-Alaikum,\n\n"
        f"Your one-time verification code for {inst} student support is: {code}\n"
        f"This code expires in {settings.OTP_EXPIRY_MINUTES} minutes.\n\n"
        f"If you did not request this code, please ignore this email.\n"
    )
    try:
        return await asyncio.to_thread(
            _send_smtp_sync,
            settings.SMTP_HOST,
            settings.SMTP_PORT,
            settings.SMTP_USER,
            settings.SMTP_PASS,
            sender,
            to_email,
            subject,
            body,
        )
    except Exception as exc:
        logger.warning("Failed to send OTP email to %s: %s", to_email, exc)
        return False


async def default_send_otp(target: str, code: str) -> bool:
    """Zero-cost OTP router matching ``ToolContext.send_otp_fn(target, code) -> bool``.

    Routes email addresses to free Gmail SMTP and phone numbers to self-hosted WAHA WhatsApp.
    """
    settings = get_settings()
    if "@" in target and not target.endswith("@c.us") and not target.endswith("@s.whatsapp.net"):
        return await send_email_otp(target, code)

    text = (
        f"{settings.INSTITUTE_NAME} verification code: {code}\n"
        f"Valid for {settings.OTP_EXPIRY_MINUTES} minutes. Do not share this code with anyone."
    )
    return await send_whatsapp_text(target, text)
