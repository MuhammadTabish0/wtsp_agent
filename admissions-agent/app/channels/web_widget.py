"""Built-in zero-cost Website Chat Widget endpoints (REST + WebSocket)."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.base import format_numbered_options
from app.channels.waha import default_send_otp
from app.config import get_settings
from app.db.models import AuditLog, Contact, Conversation, Message, Ticket
from app.db.session import get_db, get_session_factory
from app.gateway.locks import get_lock_manager
from app.agent.guards import mask_pii
from app.gateway.rate_limit import get_widget_rate_limiter

logger = logging.getLogger(__name__)

router = APIRouter(tags=["web-chat"])

DEFAULT_QUICK_REPLIES = [
    "View courses & fees",
    "Book a free demo class",
    "Check my student enrolment / timetable",
    "Talk to a human counsellor",
]

OPT_OUT_KEYWORDS = {"stop", "unsubscribe", "opt out", "optout", "cancel reminders"}


class WebSocketHub:
    """Manages active browser WebSocket connections per conversation."""

    def __init__(self) -> None:
        self._connections: dict[str, set[WebSocket]] = {}

    async def connect(self, conversation_id: str, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.setdefault(conversation_id, set()).add(ws)

    def disconnect(self, conversation_id: str, ws: WebSocket) -> None:
        conns = self._connections.get(conversation_id)
        if conns is not None:
            conns.discard(ws)
            if not conns:
                self._connections.pop(conversation_id, None)

    async def broadcast(self, conversation_id: str, payload: dict[str, Any]) -> int:
        conns = list(self._connections.get(str(conversation_id), ()))
        delivered = 0
        dead: list[WebSocket] = []
        for ws in conns:
            try:
                await ws.send_json(payload)
                delivered += 1
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(str(conversation_id), ws)
        return delivered


ws_hub = WebSocketHub()


class WebWidgetChannelAdapter:
    """ChannelAdapter implementation pushing messages to connected web widget clients."""

    channel_name: str = "web"

    async def send_text(
        self,
        recipient_id: str,
        text: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        delivered = await ws_hub.broadcast(
            recipient_id,
            {
                "type": "message",
                "sender": kwargs.get("sender", "ai"),
                "body": text,
                "quick_replies": kwargs.get("quick_replies", []),
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        return {"ok": True, "provider": "web_widget", "delivered_sockets": delivered}

    async def send_buttons_or_numbered(
        self,
        recipient_id: str,
        text: str,
        options: list[str],
        **kwargs: Any,
    ) -> dict[str, Any]:
        formatted = format_numbered_options(text, options)
        return await self.send_text(
            recipient_id,
            formatted,
            quick_replies=options,
            **kwargs,
        )

    async def send_private_note(
        self,
        conversation_external_id: str,
        note: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return {"ok": True, "stored_locally": True}


web_widget_adapter = WebWidgetChannelAdapter()


def build_welcome_greeting() -> tuple[str, list[str]]:
    settings = get_settings()
    greeting = (
        f"Assalam-o-Alaikum! Welcome to {settings.INSTITUTE_NAME}. "
        f"I am {settings.ASSISTANT_NAME}, an AI admissions & student support assistant "
        f"(English, Urdu, and Roman Urdu supported). "
        f"You can ask to speak with a human counsellor anytime.\n\n"
        f"How can I help you today?"
    )
    return greeting, list(DEFAULT_QUICK_REPLIES)


class CreateSessionRequest(BaseModel):
    full_name: str | None = Field(default=None, max_length=120)
    preferred_language: str | None = Field(default="en", max_length=16)
    source: str | None = Field(default=None, max_length=120)


class CreateSessionResponse(BaseModel):
    conversation_id: str
    contact_id: str
    status: str
    welcome_message: str
    quick_replies: list[str]
    is_ai: bool = True


class SendWebMessageRequest(BaseModel):
    conversation_id: str
    message: str = Field(..., min_length=1, max_length=4000)


class SendWebMessageResponse(BaseModel):
    conversation_id: str
    status: str
    reply: str | None
    silent: bool = False
    handed_off: bool = False
    quick_replies: list[str] = Field(default_factory=list)
    status_note: str | None = None
    created_at: str | None = None


class WebHandoffRequest(BaseModel):
    conversation_id: str
    reason: str | None = Field(default="student_request", max_length=120)
    summary: str | None = Field(default=None, max_length=1000)


class WebHandoffResponse(BaseModel):
    conversation_id: str
    ticket_id: str
    status: str
    reply: str
    support_hours: str


class MessageItem(BaseModel):
    id: int
    sender: str
    body: str
    created_at: str


class HistoryResponse(BaseModel):
    conversation_id: str
    status: str
    messages: list[MessageItem]


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _parse_uuid(value: str, label: str = "conversation_id") -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid {label}") from exc


async def _process_web_turn(
    db: AsyncSession,
    conv: Conversation,
    contact: Contact,
    text: str,
) -> SendWebMessageResponse:
    from app.admin.staff_inbox import notify_staff
    from app.agent.orchestrator import handle_student_message

    now = datetime.now(timezone.utc)
    conv.last_inbound_at = now
    # Never store CNIC / card numbers, even on paths that skip the agent.
    stored_text, _ = mask_pii(text)

    normalized = text.strip().lower()
    if normalized in OPT_OUT_KEYWORDS:
        contact.opted_out_at = now
        contact.marketing_opt_in = False
        student_msg = Message(
            conversation_id=conv.id,
            sender="student",
            body=stored_text,
        )
        confirm_text = (
            "You have been unsubscribed from automated reminders and follow-ups. "
            "You will not receive further automated messages. Reply anytime if you need help."
        )
        ai_msg = Message(
            conversation_id=conv.id,
            sender="ai",
            body=confirm_text,
            model="code-opt-out",
            provider="system",
        )
        db.add(student_msg)
        db.add(ai_msg)
        db.add(
            AuditLog(
                actor=f"contact:{contact.id}",
                action="opt_out",
                entity="contact",
                entity_id=str(contact.id),
                data={"channel": "web", "keyword": normalized},
            )
        )
        await db.commit()
        return SendWebMessageResponse(
            conversation_id=str(conv.id),
            status=conv.status,
            reply=confirm_text,
            silent=False,
            handed_off=False,
        )

    # If human owns the conversation, persist the student's message and stay completely silent
    if conv.status == "human":
        student_msg = Message(
            conversation_id=conv.id,
            sender="student",
            body=stored_text,
        )
        db.add(student_msg)
        await db.commit()
        await notify_staff(
            "student_message",
            {"conversation_id": str(conv.id), "body": stored_text, "channel": "web"},
        )
        return SendWebMessageResponse(
            conversation_id=str(conv.id),
            status="human",
            reply=None,
            silent=True,
            handed_off=True,
            status_note="Your message was delivered directly to our human team. A counsellor will reply here shortly.",
            created_at=now.isoformat(),
        )

    async with get_lock_manager().lock(str(conv.id)):
        agent_reply = await handle_student_message(
            db=db,
            conversation_id=conv.id,
            contact_id=contact.id,
            message_text=text,
            channel="web",
            save_student_message=True,
            send_otp_fn=default_send_otp,
            notify_staff_fn=notify_staff,
        )
        await db.commit()

    await db.refresh(conv)
    quick_replies = [] if agent_reply.handed_off else []
    return SendWebMessageResponse(
        conversation_id=str(conv.id),
        status=conv.status,
        reply=agent_reply.text,
        silent=agent_reply.silent,
        handed_off=agent_reply.handed_off,
        quick_replies=quick_replies,
        created_at=datetime.now(timezone.utc).isoformat(),
    )


@router.get("/api/chat/config")
async def get_chat_widget_config() -> dict[str, Any]:
    """Public non-sensitive configuration for embedding the live demo chatbot on any website."""
    settings = get_settings()
    greeting, quick_replies = build_welcome_greeting()
    return {
        "online": True,
        "institute_name": settings.INSTITUTE_NAME,
        "assistant_name": settings.ASSISTANT_NAME,
        "support_hours": settings.INSTITUTE_SUPPORT_HOURS,
        "welcome_message": greeting,
        "quick_replies": quick_replies,
        "languages": ["English", "اردو", "Roman Urdu"],
        "theme": {
            "bg": "#eef0e8",
            "dark": "#0e0f0c",
            "dark_surface": "#1a1c17",
            "lime": "#b8e36a",
            "lime_soft": "#e3f3c4",
            "font_heading": "Bricolage Grotesque",
            "font_body": "DM Sans",
        },
        "endpoints": {
            "session": "/api/chat/session",
            "message": "/api/chat/message",
            "history": "/api/chat/history/{conversation_id}",
            "handoff": "/api/chat/handoff",
            "websocket": "/ws/chat/{conversation_id}",
            "embed_iframe": "/embed/chat",
            "widget_script": "/static/widget.js",
        },
    }


@router.post("/api/chat/handoff", response_model=WebHandoffResponse)
async def request_web_handoff(
    payload: WebHandoffRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> WebHandoffResponse:
    """Direct 1-click human handoff endpoint for website demo buttons ('Talk to a person')."""
    from app.admin.staff_inbox import notify_staff

    settings = get_settings()
    rl = await get_widget_rate_limiter().check(
        f"handoff:{_client_ip(request)}",
        max_requests=max(10, settings.RATE_LIMIT_PER_MINUTE),
    )
    if not rl.allowed:
        raise HTTPException(status_code=429, detail="Too many requests. Please wait a moment.")

    conv_uuid = _parse_uuid(payload.conversation_id)
    conv = await db.get(Conversation, conv_uuid)
    if conv is None or conv.channel != "web":
        raise HTTPException(status_code=404, detail="Conversation not found")

    clean_reason = (payload.reason or "student_request").strip()[:120]
    clean_summary, _ = mask_pii(
        (payload.summary or "Website visitor clicked 'Talk to a person' from the live chat demo.").strip()
    )

    now = datetime.now(timezone.utc)
    conv.status = "human"
    conv.handoff_reason = clean_reason
    conv.handoff_summary = clean_summary
    conv.last_inbound_at = now

    reply_text = (
        f"I have connected your chat to the {settings.INSTITUTE_NAME} team. "
        f"A human counsellor will reply right here during support hours ({settings.INSTITUTE_SUPPORT_HOURS})."
    )

    db.add(
        Message(
            conversation_id=conv.id,
            sender="system",
            body=f"[Web Handoff | Reason: {clean_reason}]\n{clean_summary}",
            is_private=True,
        )
    )
    db.add(
        Message(
            conversation_id=conv.id,
            sender="ai",
            body=reply_text,
            model="direct-handoff",
            provider="system",
        )
    )
    ticket = Ticket(
        conversation_id=conv.id,
        category=f"handoff:{clean_reason[:60]}",
        summary=clean_summary,
        status="open",
    )
    db.add(ticket)
    await db.commit()
    await db.refresh(ticket)

    await notify_staff(
        "handoff",
        {
            "conversation_id": str(conv.id),
            "contact_id": str(conv.contact_id),
            "ticket_id": str(ticket.id),
            "channel": "web",
            "reason": clean_reason,
            "summary": clean_summary,
        },
    )
    await ws_hub.broadcast(
        str(conv.id),
        {"type": "status", "status": "human", "message": reply_text},
    )

    return WebHandoffResponse(
        conversation_id=str(conv.id),
        ticket_id=str(ticket.id),
        status="human",
        reply=reply_text,
        support_hours=settings.INSTITUTE_SUPPORT_HOURS,
    )


@router.post("/api/chat/session", response_model=CreateSessionResponse)
async def create_chat_session(
    request: Request,
    payload: CreateSessionRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> CreateSessionResponse:
    """Create a new website chat contact + conversation and return the AI welcome greeting."""
    settings = get_settings()
    rl = await get_widget_rate_limiter().check(
        f"session:{_client_ip(request)}",
        max_requests=max(10, settings.RATE_LIMIT_PER_MINUTE),
    )
    if not rl.allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many chat sessions started. Please wait a moment.",
        )

    req = payload or CreateSessionRequest()
    contact = Contact(
        full_name=req.full_name,
        preferred_language=req.preferred_language or "en",
    )
    db.add(contact)
    await db.flush()

    conv = Conversation(
        contact_id=contact.id,
        channel="web",
        status="bot",
    )
    db.add(conv)
    await db.flush()

    greeting, quick_replies = build_welcome_greeting()
    welcome_with_options = format_numbered_options(greeting, quick_replies)
    db.add(
        Message(
            conversation_id=conv.id,
            sender="ai",
            body=welcome_with_options,
            model="system-greeting",
            provider="system",
        )
    )
    await db.commit()

    return CreateSessionResponse(
        conversation_id=str(conv.id),
        contact_id=str(contact.id),
        status=conv.status,
        welcome_message=welcome_with_options,
        quick_replies=quick_replies,
        is_ai=True,
    )


@router.post("/api/chat/message", response_model=SendWebMessageResponse)
async def send_chat_message(
    payload: SendWebMessageRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> SendWebMessageResponse:
    """Send a student message from the website chat widget and receive the AI reply."""
    settings = get_settings()
    ip_rl = await get_widget_rate_limiter().check(
        f"ip:{_client_ip(request)}",
        max_requests=max(15, settings.RATE_LIMIT_PER_MINUTE),
    )
    if not ip_rl.allowed:
        raise HTTPException(
            status_code=429,
            detail="You are sending messages too quickly. Please wait a moment.",
        )

    conv_uuid = _parse_uuid(payload.conversation_id)
    conv = await db.get(Conversation, conv_uuid)
    # Only website conversations are reachable here; a WhatsApp/Chatwoot
    # conversation ID must never let someone read or write that chat.
    if conv is None or conv.channel != "web":
        raise HTTPException(status_code=404, detail="Conversation not found")

    contact = await db.get(Contact, conv.contact_id)
    if contact is None:
        raise HTTPException(status_code=404, detail="Contact not found")

    # Quick-reply number shortcut (e.g., typing "1", "2", "3", "4" right after greeting)
    msg_text = payload.message.strip()
    if msg_text in {"1", "2", "3", "4"}:
        idx = int(msg_text) - 1
        if 0 <= idx < len(DEFAULT_QUICK_REPLIES):
            msg_text = DEFAULT_QUICK_REPLIES[idx]

    result = await _process_web_turn(db, conv, contact, msg_text)

    if result.reply:
        await ws_hub.broadcast(
            str(conv.id),
            {
                "type": "message",
                "sender": "ai",
                "body": result.reply,
                "status": result.status,
                "handed_off": result.handed_off,
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        )
    return result


@router.get("/api/chat/history/{conversation_id}", response_model=HistoryResponse)
async def get_chat_history(
    conversation_id: str,
    db: AsyncSession = Depends(get_db),
) -> HistoryResponse:
    """Return non-private messages for a website chat conversation."""
    conv_uuid = _parse_uuid(conversation_id)
    conv = await db.get(Conversation, conv_uuid)
    # Only website conversations are reachable here; a WhatsApp/Chatwoot
    # conversation ID must never let someone read or write that chat.
    if conv is None or conv.channel != "web":
        raise HTTPException(status_code=404, detail="Conversation not found")

    stmt = (
        select(Message)
        .where(
            Message.conversation_id == conv.id,
            Message.is_private.is_(False),
        )
        .order_by(Message.id.asc())
    )
    rows = (await db.execute(stmt)).scalars().all()
    return HistoryResponse(
        conversation_id=str(conv.id),
        status=conv.status,
        messages=[
            MessageItem(
                id=m.id,
                sender=m.sender,
                body=m.body or "",
                created_at=m.created_at.isoformat() if m.created_at else "",
            )
            for m in rows
        ],
    )


@router.websocket("/ws/chat/{conversation_id}")
async def websocket_chat(websocket: WebSocket, conversation_id: str) -> None:
    """Real-time WebSocket endpoint for website chat (AI + live staff replies)."""
    try:
        conv_uuid = uuid.UUID(conversation_id)
    except ValueError:
        await websocket.close(code=1008, reason="Invalid conversation_id")
        return

    session_factory = get_session_factory()
    async with session_factory() as db:
        existing = await db.get(Conversation, conv_uuid)
        if existing is None or existing.channel != "web":
            await websocket.close(code=1008, reason="Conversation not found")
            return

    await ws_hub.connect(conversation_id, websocket)

    try:
        while True:
            data = await websocket.receive_json()
            msg_text = str(data.get("message", "")).strip()
            if not msg_text:
                continue
            if len(msg_text) > 4000:
                await websocket.send_json(
                    {"type": "error", "detail": "Message too long (max 4000 characters)."}
                )
                continue

            rl = await get_widget_rate_limiter().check(f"ws:{conversation_id}")
            if not rl.allowed:
                await websocket.send_json(
                    {
                        "type": "error",
                        "detail": "Rate limit exceeded. Please wait a few seconds.",
                    }
                )
                continue

            if msg_text in {"1", "2", "3", "4"}:
                msg_text = DEFAULT_QUICK_REPLIES[int(msg_text) - 1]

            async with session_factory() as db:
                conv = await db.get(Conversation, conv_uuid)
                if conv is None or conv.channel != "web":
                    await websocket.send_json(
                        {"type": "error", "detail": "Conversation not found."}
                    )
                    continue
                contact = await db.get(Contact, conv.contact_id)
                if contact is None:
                    await websocket.send_json({"type": "error", "detail": "Contact not found."})
                    continue

                result = await _process_web_turn(db, conv, contact, msg_text)

            if result.reply:
                await websocket.send_json(
                    {
                        "type": "message",
                        "sender": "ai",
                        "body": result.reply,
                        "status": result.status,
                        "handed_off": result.handed_off,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
            elif result.silent:
                await websocket.send_json(
                    {
                        "type": "status",
                        "status": result.status,
                        "silent": True,
                    }
                )
    except WebSocketDisconnect:
        ws_hub.disconnect(conversation_id, websocket)
    except Exception as exc:
        logger.warning("WebSocket error for %s: %s", conversation_id, exc)
        ws_hub.disconnect(conversation_id, websocket)
