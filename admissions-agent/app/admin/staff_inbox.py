"""Lightweight Staff Handoff Inbox API (M8) with role-aware auth & live delivery."""

from __future__ import annotations

import base64
import hmac
import logging
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.chatwoot import get_chatwoot_client
from app.channels.waha import get_waha_client
from app.channels.web_widget import ws_hub
from app.config import get_settings
from app.db.models import AuditLog, Contact, Conversation, Lead, Message, Ticket
from app.db.session import get_db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/staff", tags=["staff-inbox"])

_recent_alerts: deque[dict[str, Any]] = deque(maxlen=100)


async def notify_staff(event: str, payload: dict[str, Any]) -> None:
    """Staff alert hook matching ``ToolContext.notify_staff_fn(event, payload)``."""
    entry = {
        "id": uuid.uuid4().hex[:12],
        "event": event,
        "payload": payload,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _recent_alerts.appendleft(entry)
    logger.info("Staff alert [%s]: %s", event, payload)


def _staff_users() -> dict[str, tuple[str, str]]:
    """Return mapping of username -> (password, role)."""
    settings = get_settings()
    return {
        settings.ADMIN_USERNAME: (settings.ADMIN_PASSWORD, "admin"),
        "counsellor": (settings.ADMIN_PASSWORD, "counsellor"),
        "viewer": (settings.ADMIN_PASSWORD, "viewer"),
    }


def _authenticate_staff(request: Request, require_write: bool = False) -> dict[str, str]:
    """Authenticate staff via session cookie or HTTP Basic auth.

    In production (``APP_ENV == 'production'``), credentials are strictly required.
    In local dev/test mode, valid credentials are verified when supplied and
    missing credentials default to local dev admin so automated tests work smoothly.
    """
    settings = get_settings()
    users = _staff_users()

    # 1. Check session cookie (set via SQLAdmin or /api/staff/login)
    session = request.scope.get("session")
    if isinstance(session, dict) and session.get("staff_user"):
        user = str(session["staff_user"])
        role = str(session.get("staff_role", "viewer"))
        if require_write and role == "viewer":
            raise HTTPException(status_code=403, detail="Viewer role cannot modify conversations")
        return {"username": user, "role": role}

    # 2. Check HTTP Basic Auth header
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
            username, password = decoded.split(":", 1)
        except Exception as exc:
            raise HTTPException(status_code=401, detail="Malformed Authorization header") from exc

        expected = users.get(username)
        if expected is None or not hmac.compare_digest(password, expected[0]):
            raise HTTPException(status_code=401, detail="Invalid staff credentials")
        role = expected[1]
        if require_write and role == "viewer":
            raise HTTPException(status_code=403, detail="Viewer role cannot modify conversations")
        return {"username": username, "role": role}

    if settings.APP_ENV == "production":
        raise HTTPException(
            status_code=401,
            detail="Staff authentication required",
            headers={"WWW-Authenticate": "Basic"},
        )

    return {"username": settings.ADMIN_USERNAME, "role": "admin"}


def _parse_uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid conversation_id") from exc


class StaffLoginRequest(BaseModel):
    username: str
    password: str


class StaffReplyRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    is_private: bool = False


class StaffResolveRequest(BaseModel):
    return_to_bot: bool = False
    note: str | None = Field(default=None, max_length=1000)


@router.post("/login")
async def staff_login(payload: StaffLoginRequest, request: Request) -> dict[str, Any]:
    users = _staff_users()
    expected = users.get(payload.username)
    if expected is None or not hmac.compare_digest(payload.password, expected[0]):
        raise HTTPException(status_code=401, detail="Invalid username or password")

    role = expected[1]
    if "session" in request.scope:
        request.session["staff_user"] = payload.username
        request.session["staff_role"] = role
        request.session["token"] = f"{payload.username}:{role}"
    return {"ok": True, "username": payload.username, "role": role}


@router.post("/logout")
async def staff_logout(request: Request) -> dict[str, Any]:
    if "session" in request.scope:
        request.session.clear()
    return {"ok": True}


@router.get("/alerts")
async def list_staff_alerts(request: Request) -> dict[str, Any]:
    _authenticate_staff(request, require_write=False)
    return {"alerts": list(_recent_alerts)}


@router.get("/conversations")
async def list_conversations(
    request: Request,
    status: str | None = None,
    channel: str | None = None,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """List conversations for the Staff Handoff Inbox (human-queued shown first)."""
    _authenticate_staff(request, require_write=False)

    stmt = (
        select(Conversation, Contact)
        .join(Contact, Conversation.contact_id == Contact.id)
        .order_by(desc(Conversation.last_inbound_at), desc(Conversation.created_at))
        .limit(min(max(limit, 1), 200))
    )
    if status and status != "all":
        stmt = stmt.where(Conversation.status == status)
    if channel and channel != "all":
        stmt = stmt.where(Conversation.channel == channel)

    rows = (await db.execute(stmt)).all()
    items: list[dict[str, Any]] = []

    for conv, contact in rows:
        last_msg = (
            await db.execute(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        msg_count = (
            await db.execute(
                select(func.count(Message.id)).where(Message.conversation_id == conv.id)
            )
        ).scalar_one()

        items.append(
            {
                "id": str(conv.id),
                "contact_id": str(contact.id),
                "contact_name": contact.full_name or "Student",
                "phone_e164": contact.phone_e164,
                "wa_bsuid": contact.wa_bsuid,
                "opted_out": contact.opted_out_at is not None,
                "channel": conv.channel,
                "status": conv.status,
                "handoff_reason": conv.handoff_reason,
                "handoff_summary": conv.handoff_summary,
                "message_count": int(msg_count or 0),
                "last_message": (last_msg.body or "")[:160] if last_msg else "",
                "last_sender": last_msg.sender if last_msg else None,
                "last_inbound_at": conv.last_inbound_at.isoformat() if conv.last_inbound_at else None,
                "created_at": conv.created_at.isoformat() if conv.created_at else None,
            }
        )

    # Sort human-handed-off conversations to top so counsellors see urgent handoffs first
    priority = {"human": 0, "bot": 1, "closed": 2}
    items.sort(key=lambda item: priority.get(item["status"], 9))

    return {"conversations": items, "total": len(items)}


@router.get("/conversations/{conversation_id}")
async def get_conversation_detail(
    conversation_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Fetch full message history (including AI private handoff summaries), leads, and tickets."""
    _authenticate_staff(request, require_write=False)

    conv_uuid = _parse_uuid(conversation_id)
    conv = await db.get(Conversation, conv_uuid)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    contact = await db.get(Contact, conv.contact_id)
    msgs = (
        await db.execute(
            select(Message)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.id.asc())
        )
    ).scalars().all()
    leads = (
        await db.execute(select(Lead).where(Lead.contact_id == conv.contact_id))
    ).scalars().all()
    tickets = (
        await db.execute(select(Ticket).where(Ticket.conversation_id == conv.id))
    ).scalars().all()

    return {
        "conversation": {
            "id": str(conv.id),
            "channel": conv.channel,
            "status": conv.status,
            "handoff_reason": conv.handoff_reason,
            "handoff_summary": conv.handoff_summary,
            "last_inbound_at": conv.last_inbound_at.isoformat() if conv.last_inbound_at else None,
            "created_at": conv.created_at.isoformat() if conv.created_at else None,
        },
        "contact": {
            "id": str(contact.id) if contact else None,
            "full_name": contact.full_name if contact else "Student",
            "phone_e164": contact.phone_e164 if contact else None,
            "phone_verified": bool(contact and contact.phone_verified_at is not None),
            "email": contact.email if contact else None,
            "opted_out": bool(contact and contact.opted_out_at is not None),
        },
        "messages": [
            {
                "id": m.id,
                "sender": m.sender,
                "body": m.body or "",
                "is_private": bool(m.is_private),
                "model": m.model,
                "provider": m.provider,
                "latency_ms": m.latency_ms,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in msgs
        ],
        "leads": [
            {
                "id": str(ld.id),
                "stage": ld.stage,
                "score": ld.score,
                "city": ld.city,
                "education_level": ld.education_level,
                "preferred_time": ld.preferred_time,
                "source": ld.source,
            }
            for ld in leads
        ],
        "tickets": [
            {
                "id": str(tk.id),
                "category": tk.category,
                "summary": tk.summary,
                "status": tk.status,
                "created_at": tk.created_at.isoformat() if tk.created_at else None,
            }
            for tk in tickets
        ],
    }


@router.post("/conversations/{conversation_id}/takeover")
async def takeover_conversation(
    conversation_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Assign conversation to a human counsellor; AI stays completely silent while status == 'human'."""
    staff = _authenticate_staff(request, require_write=True)

    conv_uuid = _parse_uuid(conversation_id)
    conv = await db.get(Conversation, conv_uuid)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    prev_status = conv.status
    conv.status = "human"
    db.add(
        Message(
            conversation_id=conv.id,
            sender="system",
            body=f"Staff member ({staff['username']}) took over this conversation.",
            is_private=True,
        )
    )
    db.add(
        AuditLog(
            actor=f"staff:{staff['username']}",
            action="conversation_takeover",
            entity="conversation",
            entity_id=str(conv.id),
            data={"previous_status": prev_status, "new_status": "human"},
        )
    )
    await db.commit()

    await ws_hub.broadcast(
        str(conv.id),
        {"type": "status", "status": "human", "message": "A human counsellor has joined the chat."},
    )
    return {
        "ok": True,
        "conversation_id": str(conv.id),
        "status": conv.status,
        "taken_over_by": staff["username"],
    }


@router.post("/conversations/{conversation_id}/reply")
async def staff_reply(
    conversation_id: str,
    payload: StaffReplyRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Send a reply from a staff counsellor to the student (and ensure AI stays silent)."""
    staff = _authenticate_staff(request, require_write=True)

    conv_uuid = _parse_uuid(conversation_id)
    conv = await db.get(Conversation, conv_uuid)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    contact = await db.get(Contact, conv.contact_id)

    # Ensure conversation is owned by human so AI never talks over staff
    if not payload.is_private and conv.status != "human":
        conv.status = "human"

    msg = Message(
        conversation_id=conv.id,
        sender="staff",
        body=payload.message.strip(),
        is_private=payload.is_private,
    )
    db.add(msg)
    db.add(
        AuditLog(
            actor=f"staff:{staff['username']}",
            action="staff_private_note" if payload.is_private else "staff_reply",
            entity="conversation",
            entity_id=str(conv.id),
            data={"is_private": payload.is_private, "length": len(payload.message)},
        )
    )
    await db.commit()
    await db.refresh(msg)

    delivery: dict[str, Any] = {"ok": True, "channel": conv.channel}
    if not payload.is_private:
        if conv.chatwoot_conversation_id is not None:
            delivery = await get_chatwoot_client().send_text(
                str(conv.chatwoot_conversation_id), msg.body or ""
            )
        elif conv.channel == "whatsapp" and contact is not None:
            target = contact.wa_bsuid or contact.phone_e164
            if target:
                delivery = await get_waha_client().send_text(target, msg.body or "")
        elif conv.channel == "web":
            sockets = await ws_hub.broadcast(
                str(conv.id),
                {
                    "type": "message",
                    "sender": "staff",
                    "body": msg.body or "",
                    "status": conv.status,
                    "created_at": msg.created_at.isoformat() if msg.created_at else "",
                },
            )
            delivery = {"ok": True, "channel": "web", "delivered_sockets": sockets}

    return {
        "ok": True,
        "conversation_id": str(conv.id),
        "message_id": msg.id,
        "status": conv.status,
        "delivery": delivery,
    }


@router.post("/conversations/{conversation_id}/resolve")
async def resolve_conversation(
    conversation_id: str,
    request: Request,
    payload: StaffResolveRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Close a conversation or return control back to the AI assistant."""
    staff = _authenticate_staff(request, require_write=True)
    req = payload or StaffResolveRequest()

    conv_uuid = _parse_uuid(conversation_id)
    conv = await db.get(Conversation, conv_uuid)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    prev_status = conv.status
    new_status = "bot" if req.return_to_bot else "closed"
    conv.status = new_status

    note_body = (
        f"Staff member ({staff['username']}) returned conversation to AI."
        if req.return_to_bot
        else f"Staff member ({staff['username']}) resolved and closed conversation."
    )
    if req.note:
        note_body = f"{note_body} Note: {req.note}"

    db.add(
        Message(
            conversation_id=conv.id,
            sender="system",
            body=note_body,
            is_private=True,
        )
    )
    db.add(
        AuditLog(
            actor=f"staff:{staff['username']}",
            action="conversation_return_to_bot" if req.return_to_bot else "conversation_resolve",
            entity="conversation",
            entity_id=str(conv.id),
            data={"previous_status": prev_status, "new_status": new_status},
        )
    )
    await db.commit()

    await ws_hub.broadcast(
        str(conv.id),
        {"type": "status", "status": new_status},
    )
    return {
        "ok": True,
        "conversation_id": str(conv.id),
        "status": conv.status,
        "returned_to_bot": req.return_to_bot,
    }
