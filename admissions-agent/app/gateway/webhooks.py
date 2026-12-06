"""FastAPI message gateway webhooks: WAHA Core (WhatsApp) and optional Chatwoot CE."""

from __future__ import annotations

import hashlib
import hmac
import inspect
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.guards import mask_pii
from app.channels.chatwoot import get_chatwoot_client
from app.channels.waha import (
    default_send_otp,
    extract_e164_from_chat_id,
    get_waha_client,
)
from app.config import get_settings
from app.db.models import AuditLog, Contact, Conversation, Message
from app.db.session import get_db, get_session_factory
from app.gateway.debounce import get_debouncer
from app.gateway.dedup import get_deduplicator
from app.gateway.locks import get_lock_manager
from app.gateway.rate_limit import get_contact_rate_limiter

logger = logging.getLogger(__name__)

router = APIRouter(tags=["webhooks"])

OPT_OUT_KEYWORDS = {
    "stop",
    "unsubscribe",
    "opt out",
    "optout",
    "stop reminders",
    "band karo",
}

MEDIA_ONLY_REPLY = (
    "Thank you for your message! I can currently read text messages only "
    "(voice notes and files are not supported yet).\n"
    "Please type your question in English, Urdu, or Roman Urdu, or reply "
    "'human' if you would like a counsellor to assist you."
)

OPT_OUT_CONFIRM_REPLY = (
    "You have been unsubscribed from automated reminders and follow-ups. "
    "You will not receive any further automated messages from us. "
    "If you ever need admissions help again, feel free to message anytime."
)

RATE_LIMIT_REPLY = (
    "You are sending messages very quickly. Please wait a minute and try again, "
    "or reply 'human' to reach our admissions team."
)


def _verify_webhook_secret(request: Request, raw_body: bytes) -> None:
    """Validate X-Webhook-Secret or HMAC-SHA256 signature when WEBHOOK_SECRET is configured."""
    settings = get_settings()
    secret = settings.WEBHOOK_SECRET
    if not secret:
        return

    header_secret = (
        request.headers.get("x-webhook-secret")
        or request.headers.get("x-api-key")
        or request.query_params.get("secret")
    )
    if header_secret and hmac.compare_digest(header_secret, secret):
        return

    sig_header = (
        request.headers.get("x-webhook-hmac")
        or request.headers.get("x-hub-signature-256")
        or request.headers.get("x-chatwoot-signature")
    )
    if sig_header:
        sig_value = sig_header.split("=", 1)[-1].strip().lower()
        # WAHA sends X-Webhook-Hmac-Algorithm (sha512 by default); others use sha256.
        algo_name = (request.headers.get("x-webhook-hmac-algorithm") or "").strip().lower()
        if algo_name in ("sha512", "sha-512"):
            candidates = [hashlib.sha512]
        elif algo_name in ("sha256", "sha-256"):
            candidates = [hashlib.sha256]
        else:
            candidates = [hashlib.sha256, hashlib.sha512]
        for algo in candidates:
            expected = hmac.new(secret.encode("utf-8"), raw_body, algo).hexdigest()
            if hmac.compare_digest(sig_value, expected):
                return

    raise HTTPException(status_code=401, detail="Invalid webhook authentication")


def _is_ignored_whatsapp_chat(chat_id: str) -> bool:
    if not chat_id:
        return True
    lowered = chat_id.lower()
    return (
        lowered.endswith("@g.us")
        or lowered == "status@broadcast"
        or lowered.endswith("@broadcast")
        or lowered.endswith("@newsletter")
    )


async def _get_or_create_whatsapp_contact_and_conv(
    db: AsyncSession,
    chat_id: str,
    sender_name: str | None = None,
    bsuid: str | None = None,
) -> tuple[Contact, Conversation]:
    """Find or create a WhatsApp Contact (verified via WhatsApp identity) and active Conversation."""
    phone_e164 = extract_e164_from_chat_id(chat_id)
    wa_key = bsuid or chat_id
    now = datetime.now(timezone.utc)

    contact: Contact | None = None
    if wa_key:
        res = await db.execute(select(Contact).where(Contact.wa_bsuid == wa_key))
        contact = res.scalar_one_or_none()

    if contact is None and phone_e164:
        res = await db.execute(select(Contact).where(Contact.phone_e164 == phone_e164))
        contact = res.scalar_one_or_none()

    if contact is None:
        contact = Contact(
            full_name=sender_name,
            phone_e164=phone_e164,
            phone_verified_at=now if phone_e164 else None,
            wa_bsuid=wa_key,
        )
        db.add(contact)
        await db.flush()
    else:
        if sender_name and not contact.full_name:
            contact.full_name = sender_name
        if wa_key and not contact.wa_bsuid:
            contact.wa_bsuid = wa_key
        if phone_e164 and not contact.phone_e164:
            contact.phone_e164 = phone_e164
            contact.phone_verified_at = now

    conv_res = await db.execute(
        select(Conversation)
        .where(
            Conversation.contact_id == contact.id,
            Conversation.channel == "whatsapp",
            Conversation.status != "closed",
        )
        .order_by(Conversation.created_at.desc())
        .limit(1)
    )
    conv = conv_res.scalar_one_or_none()
    if conv is None:
        conv = Conversation(
            contact_id=contact.id,
            channel="whatsapp",
            status="bot",
            last_inbound_at=now,
        )
        db.add(conv)
        await db.flush()
    else:
        conv.last_inbound_at = now

    return contact, conv


async def _run_agent_turn_and_send(
    app: Any,
    conversation_id: uuid.UUID,
    contact_id: uuid.UUID,
    channel: str,
    recipient_id: str,
    combined_text: str,
    chatwoot_conversation_id: int | None = None,
) -> None:
    """Acquire per-conversation lock, run AgentOrchestrator, and deliver ONE reply."""
    from app.admin.staff_inbox import notify_staff
    from app.agent.orchestrator import handle_student_message

    async def _execute_with_session(db: AsyncSession) -> None:
        async with get_lock_manager().lock(str(conversation_id)):
            conv = await db.get(Conversation, conversation_id)
            if conv is None or conv.status == "human" or conv.status == "closed":
                return

            reply = await handle_student_message(
                db=db,
                conversation_id=conversation_id,
                contact_id=contact_id,
                message_text=combined_text,
                channel=channel,
                save_student_message=False,
                send_otp_fn=default_send_otp,
                notify_staff_fn=notify_staff,
            )
            await db.commit()

            if reply.silent or not reply.text:
                return

            if chatwoot_conversation_id is not None:
                cw = get_chatwoot_client()
                await cw.send_text(str(chatwoot_conversation_id), reply.text)
                if reply.handed_off:
                    await db.refresh(conv)
                    summary = conv.handoff_summary or "Student requested human counsellor."
                    await cw.send_private_note(str(chatwoot_conversation_id), summary)
                    await cw.toggle_status(str(chatwoot_conversation_id), "open")
            elif channel == "whatsapp":
                waha = get_waha_client()
                await waha.send_text(recipient_id, reply.text)

    override_get_db = getattr(app, "dependency_overrides", {}).get(get_db)
    if override_get_db is not None:
        res = override_get_db()
        if inspect.isasyncgen(res):
            try:
                db = await res.__anext__()
                await _execute_with_session(db)
            finally:
                try:
                    await res.aclose()
                except Exception:
                    pass
        elif inspect.isawaitable(res):
            db = await res
            await _execute_with_session(db)
        else:
            await _execute_with_session(res)
    else:
        session_factory = get_session_factory()
        async with session_factory() as db:
            await _execute_with_session(db)


@router.post("/webhooks/waha")
async def waha_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Receive incoming WhatsApp messages from self-hosted WAHA Core.

    Security & loop prevention:
    - Verifies ``X-Webhook-Secret`` or HMAC signature.
    - Ignores outgoing (``fromMe``), group (``@g.us``), and status broadcasts.
    - Deduplicates by ``external_id`` (Redis + in-memory + DB fallback).
    - Handles hard-coded ``STOP`` / ``UNSUBSCRIBE`` opt-out BEFORE calling the LLM.
    - Handles voice notes / media gracefully without crashing.
    - Stays completely silent when ``conversation.status == 'human'``.
    - Debounces rapid follow-on messages into ONE combined turn.
    """
    raw_body = await request.body()
    _verify_webhook_secret(request, raw_body)

    try:
        data = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    event = str(data.get("event", "message")).lower()
    if event not in {"message", "message.any", "messages.upsert"}:
        return {"status": "ignored", "reason": f"event:{event}"}

    payload = data.get("payload") if isinstance(data.get("payload"), dict) else data

    # Ignore outgoing/bot messages to prevent infinite loops
    if payload.get("fromMe") is True:
        return {"status": "ignored", "reason": "from_me"}

    chat_id = str(payload.get("from") or payload.get("chatId") or "").strip()
    if _is_ignored_whatsapp_chat(chat_id):
        return {"status": "ignored", "reason": "group_or_status_chat"}

    external_id = str(
        payload.get("id")
        or payload.get("messageId")
        or (payload.get("_data", {}).get("id", {}).get("_serialized") if isinstance(payload.get("_data"), dict) else "")
        or ""
    ).strip() or None

    # Deduplicate by external_id (cache + DB safety net)
    if external_id:
        if await get_deduplicator().is_duplicate(external_id):
            return {"status": "duplicate", "external_id": external_id}
        existing_msg = (
            await db.execute(select(Message.id).where(Message.external_id == external_id))
        ).scalar_one_or_none()
        if existing_msg is not None:
            return {"status": "duplicate", "external_id": external_id}

    sender_name = (
        payload.get("notifyName")
        or payload.get("pushName")
        or (payload.get("_data", {}).get("notifyName") if isinstance(payload.get("_data"), dict) else None)
    )
    bsuid = payload.get("bsuid") or payload.get("author")

    contact, conv = await _get_or_create_whatsapp_contact_and_conv(
        db=db,
        chat_id=chat_id,
        sender_name=sender_name,
        bsuid=str(bsuid) if bsuid else None,
    )

    body = str(payload.get("body") or payload.get("text") or "").strip()
    has_media = bool(payload.get("hasMedia")) or str(payload.get("type", "")).lower() in {
        "ptt",
        "audio",
        "voice",
        "image",
        "video",
        "document",
        "sticker",
    }

    # Persist the incoming student message immediately for auditability & dedup.
    # CNIC / card numbers are masked before storage so they never reach the DB,
    # the staff inbox, or (via history) the LLM.
    stored_body = mask_pii(body)[0] if body else "[media/voice attachment]"
    student_msg = Message(
        conversation_id=conv.id,
        sender="student",
        external_id=external_id,
        body=stored_body,
    )
    db.add(student_msg)

    # Hard-coded STOP / UNSUBSCRIBE opt-out in code BEFORE LLM
    if body.lower() in OPT_OUT_KEYWORDS:
        contact.opted_out_at = datetime.now(timezone.utc)
        contact.marketing_opt_in = False
        db.add(
            Message(
                conversation_id=conv.id,
                sender="ai",
                body=OPT_OUT_CONFIRM_REPLY,
                model="code-opt-out",
                provider="system",
            )
        )
        db.add(
            AuditLog(
                actor=f"contact:{contact.id}",
                action="opt_out",
                entity="contact",
                entity_id=str(contact.id),
                data={"channel": "whatsapp", "keyword": body.lower()},
            )
        )
        await db.commit()
        background_tasks.add_task(get_waha_client().send_text, chat_id, OPT_OUT_CONFIRM_REPLY)
        return {
            "status": "opted_out",
            "conversation_id": str(conv.id),
            "contact_id": str(contact.id),
        }

    # If human counsellor owns conversation, stay completely silent
    if conv.status == "human":
        await db.commit()
        from app.admin.staff_inbox import notify_staff

        background_tasks.add_task(
            notify_staff,
            "student_message",
            {"conversation_id": str(conv.id), "body": stored_body, "channel": "whatsapp"},
        )
        return {
            "status": "human_owned_silent",
            "conversation_id": str(conv.id),
        }

    # Media-only / voice note fallback (v1 does not transcribe voice notes)
    if has_media and not body:
        db.add(
            Message(
                conversation_id=conv.id,
                sender="ai",
                body=MEDIA_ONLY_REPLY,
                model="media-fallback",
                provider="system",
            )
        )
        await db.commit()
        background_tasks.add_task(get_waha_client().send_text, chat_id, MEDIA_ONLY_REPLY)
        return {
            "status": "media_fallback",
            "conversation_id": str(conv.id),
        }

    if not body:
        await db.commit()
        return {"status": "ignored", "reason": "empty_body"}

    # Per-contact sliding-window rate limit
    settings = get_settings()
    rl = await get_contact_rate_limiter().check(
        str(contact.id),
        max_requests=settings.RATE_LIMIT_PER_MINUTE,
        window_seconds=60,
    )
    if not rl.allowed:
        await db.commit()
        background_tasks.add_task(get_waha_client().send_text, chat_id, RATE_LIMIT_REPLY)
        return {"status": "rate_limited", "conversation_id": str(conv.id)}

    await db.commit()

    conv_id = conv.id
    contact_id = contact.id
    app = request.app
    debounce_seconds = float(settings.DEBOUNCE_SECONDS)

    async def _on_flush(_conv_key: str, combined_text: str, _items: list[dict[str, Any]]) -> None:
        await _run_agent_turn_and_send(
            app=app,
            conversation_id=conv_id,
            contact_id=contact_id,
            channel="whatsapp",
            recipient_id=chat_id,
            combined_text=combined_text,
        )

    if debounce_seconds <= 0:
        background_tasks.add_task(
            _run_agent_turn_and_send,
            app,
            conv_id,
            contact_id,
            "whatsapp",
            chat_id,
            body,
            None,
        )
    else:
        await get_debouncer(debounce_seconds).enqueue(
            conversation_id=str(conv_id),
            text=body,
            callback=_on_flush,
            metadata={"external_id": external_id, "chat_id": chat_id},
            debounce_seconds=debounce_seconds,
        )

    return {
        "status": "accepted",
        "conversation_id": str(conv_id),
        "contact_id": str(contact_id),
    }


@router.post("/webhooks/chatwoot")
async def chatwoot_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Optional self-hosted Chatwoot CE webhook adapter.

    - Handles ``conversation_status_changed`` / ``conversation_updated`` for human takeover & resume.
    - Reacts ONLY to incoming student ``message_created`` events (ignores outgoing, staff, bot, private notes).
    - Supports deduplication, STOP opt-out, media fallback, and debouncing.
    """
    raw_body = await request.body()
    _verify_webhook_secret(request, raw_body)

    try:
        data = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    event = str(data.get("event", "")).lower()
    conv_payload = data.get("conversation") if isinstance(data.get("conversation"), dict) else data
    cw_conv_id = conv_payload.get("id")

    # Handle conversation status transitions (human takeover / resolve / return to bot)
    if event in {"conversation_status_changed", "conversation_updated"} and cw_conv_id is not None:
        cw_id_int = int(cw_conv_id)
        conv = (
            await db.execute(
                select(Conversation).where(Conversation.chatwoot_conversation_id == cw_id_int)
            )
        ).scalar_one_or_none()
        if conv is None:
            return {"status": "ignored", "reason": "unknown_conversation"}

        cw_status = str(conv_payload.get("status", "")).lower()
        assignee = conv_payload.get("meta", {}).get("assignee") if isinstance(conv_payload.get("meta"), dict) else conv_payload.get("assignee")

        if cw_status == "resolved":
            conv.status = "closed"
        elif cw_status == "open" and assignee is not None:
            conv.status = "human"
        elif cw_status == "pending":
            conv.status = "bot"

        await db.commit()
        return {"status": "updated", "conversation_id": str(conv.id), "new_status": conv.status}

    if event != "message_created":
        return {"status": "ignored", "reason": f"event:{event}"}

    # Ignore private notes, outgoing messages, and non-student senders (prevents loops)
    if data.get("private") is True:
        return {"status": "ignored", "reason": "private_note"}

    msg_type = data.get("message_type")
    if msg_type not in ("incoming", 0, "0"):
        return {"status": "ignored", "reason": f"message_type:{msg_type}"}

    sender = data.get("sender") if isinstance(data.get("sender"), dict) else {}
    sender_type = str(sender.get("type", "")).lower()
    if sender_type in {"user", "agent_bot", "agentbot"}:
        return {"status": "ignored", "reason": f"sender_type:{sender_type}"}

    msg_id = data.get("id")
    external_id = f"cw:{msg_id}" if msg_id is not None else None
    if external_id:
        if await get_deduplicator().is_duplicate(external_id):
            return {"status": "duplicate", "external_id": external_id}
        existing = (
            await db.execute(select(Message.id).where(Message.external_id == external_id))
        ).scalar_one_or_none()
        if existing is not None:
            return {"status": "duplicate", "external_id": external_id}

    if cw_conv_id is None:
        return {"status": "ignored", "reason": "missing_conversation_id"}
    cw_id_int = int(cw_conv_id)

    channel_str = str(conv_payload.get("channel", "")).lower()
    channel = "whatsapp" if "whatsapp" in channel_str else "web"
    phone = sender.get("phone_number")
    sender_name = sender.get("name")
    sender_identifier = sender.get("identifier")

    now = datetime.now(timezone.utc)
    conv = (
        await db.execute(
            select(Conversation).where(Conversation.chatwoot_conversation_id == cw_id_int)
        )
    ).scalar_one_or_none()

    if conv is None:
        contact: Contact | None = None
        if sender_identifier:
            contact = (
                await db.execute(select(Contact).where(Contact.wa_bsuid == str(sender_identifier)))
            ).scalar_one_or_none()
        if contact is None and phone:
            contact = (
                await db.execute(select(Contact).where(Contact.phone_e164 == str(phone)))
            ).scalar_one_or_none()
        if contact is None:
            contact = Contact(
                full_name=sender_name,
                phone_e164=str(phone) if phone else None,
                phone_verified_at=now if (channel == "whatsapp" and phone) else None,
                wa_bsuid=str(sender_identifier) if sender_identifier else None,
            )
            db.add(contact)
            await db.flush()

        conv = Conversation(
            contact_id=contact.id,
            channel=channel,
            chatwoot_conversation_id=cw_id_int,
            status="bot",
            last_inbound_at=now,
        )
        db.add(conv)
        await db.flush()
    else:
        contact = await db.get(Contact, conv.contact_id)
        if contact is None:
            raise HTTPException(status_code=404, detail="Contact not found")
        conv.last_inbound_at = now

    body = str(data.get("content") or "").strip()
    attachments = data.get("attachments") or []
    stored_body = mask_pii(body)[0] if body else "[attachment]"

    db.add(
        Message(
            conversation_id=conv.id,
            sender="student",
            external_id=external_id,
            body=stored_body,
        )
    )

    if body.lower() in OPT_OUT_KEYWORDS:
        contact.opted_out_at = now
        contact.marketing_opt_in = False
        db.add(
            Message(
                conversation_id=conv.id,
                sender="ai",
                body=OPT_OUT_CONFIRM_REPLY,
                model="code-opt-out",
                provider="system",
            )
        )
        db.add(
            AuditLog(
                actor=f"contact:{contact.id}",
                action="opt_out",
                entity="contact",
                entity_id=str(contact.id),
                data={"channel": channel, "keyword": body.lower()},
            )
        )
        await db.commit()
        background_tasks.add_task(
            get_chatwoot_client().send_text, str(cw_id_int), OPT_OUT_CONFIRM_REPLY
        )
        return {"status": "opted_out", "conversation_id": str(conv.id)}

    if conv.status == "human":
        await db.commit()
        return {"status": "human_owned_silent", "conversation_id": str(conv.id)}

    if attachments and not body:
        db.add(
            Message(
                conversation_id=conv.id,
                sender="ai",
                body=MEDIA_ONLY_REPLY,
                model="media-fallback",
                provider="system",
            )
        )
        await db.commit()
        background_tasks.add_task(
            get_chatwoot_client().send_text, str(cw_id_int), MEDIA_ONLY_REPLY
        )
        return {"status": "media_fallback", "conversation_id": str(conv.id)}

    if not body:
        await db.commit()
        return {"status": "ignored", "reason": "empty_body"}

    settings = get_settings()
    rl = await get_contact_rate_limiter().check(
        str(contact.id),
        max_requests=settings.RATE_LIMIT_PER_MINUTE,
        window_seconds=60,
    )
    if not rl.allowed:
        await db.commit()
        background_tasks.add_task(get_chatwoot_client().send_text, str(cw_id_int), RATE_LIMIT_REPLY)
        return {"status": "rate_limited", "conversation_id": str(conv.id)}

    await db.commit()

    conv_id = conv.id
    contact_id = contact.id
    app = request.app
    debounce_seconds = float(settings.DEBOUNCE_SECONDS)

    async def _on_flush(_conv_key: str, combined_text: str, _items: list[dict[str, Any]]) -> None:
        await _run_agent_turn_and_send(
            app=app,
            conversation_id=conv_id,
            contact_id=contact_id,
            channel=channel,
            recipient_id=str(cw_id_int),
            combined_text=combined_text,
            chatwoot_conversation_id=cw_id_int,
        )

    if debounce_seconds <= 0:
        background_tasks.add_task(
            _run_agent_turn_and_send,
            app,
            conv_id,
            contact_id,
            channel,
            str(cw_id_int),
            body,
            cw_id_int,
        )
    else:
        await get_debouncer(debounce_seconds).enqueue(
            conversation_id=str(conv_id),
            text=body,
            callback=_on_flush,
            metadata={"external_id": external_id, "chatwoot_conversation_id": cw_id_int},
            debounce_seconds=debounce_seconds,
        )

    return {
        "status": "accepted",
        "conversation_id": str(conv_id),
        "contact_id": str(contact_id),
    }
