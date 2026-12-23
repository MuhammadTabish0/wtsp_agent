"""Staff Handoff Inbox, Team Queue & Operations API (M8) with role-aware auth & live delivery."""

from __future__ import annotations

import logging
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import case, desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.auth import authenticate_staff, authenticate_staff_websocket, check_credentials
from app.channels.chatwoot import get_chatwoot_client
from app.channels.waha import get_waha_client, whatsapp_target_for_contact
from app.channels.web_widget import ws_hub
from app.config import get_settings
from app.db.models import (
    AuditLog,
    Batch,
    Booking,
    Contact,
    Conversation,
    Course,
    DemoSlot,
    Enrolment,
    KBDocument,
    Lead,
    Message,
    Ticket,
)
from app.db.session import get_db
from app.knowledge.ingest import ingest_document
from app.tools.booking import ensure_utc, format_pkt

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/staff", tags=["staff-inbox"])

_recent_alerts: deque[dict[str, Any]] = deque(maxlen=100)


class StaffWebSocketHub:
    """Broadcasts live handoff alerts and queue updates to authenticated staff dashboards."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._connections.discard(ws)

    async def broadcast(self, payload: dict[str, Any]) -> int:
        if not self._connections:
            return 0
        delivered = 0
        dead: list[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(payload)
                delivered += 1
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)
        return delivered


staff_ws_hub = StaffWebSocketHub()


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
    try:
        await staff_ws_hub.broadcast({"type": "alert", "alert": entry})
    except Exception as exc:
        logger.debug("Staff WS broadcast failed: %s", exc)


def _authenticate_staff(request: Request, require_write: bool = False) -> dict[str, str]:
    """Authenticate staff (always required; see app.admin.auth)."""
    return authenticate_staff(request, require_write=require_write)


def _parse_uuid(value: str, label: str = "conversation_id") -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid {label}") from exc


class StaffLoginRequest(BaseModel):
    username: str
    password: str


class StaffReplyRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    is_private: bool = False


class StaffResolveRequest(BaseModel):
    return_to_bot: bool = False
    note: str | None = Field(default=None, max_length=1000)
    resolve_tickets: bool = False


class TicketUpdateRequest(BaseModel):
    status: Literal["open", "in_progress", "resolved", "closed"]


class LeadUpdateRequest(BaseModel):
    stage: Literal["new", "qualified", "demo_booked", "attended", "enrolled", "lost"] | None = None
    score: Literal["hot", "warm", "cold"] | None = None
    owner_staff: str | None = Field(default=None, max_length=120)


class BookingUpdateRequest(BaseModel):
    status: Literal["confirmed", "attended", "no_show", "cancelled"]


class KBQuickAddRequest(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    body: str = Field(..., min_length=10, max_length=8000)
    owner: str | None = Field(default=None, max_length=120)


_LEAD_SCORE_RANK = {"hot": 3, "warm": 2, "cold": 1}


@router.websocket("/ws")
async def staff_events_websocket(websocket: WebSocket) -> None:
    """Real-time staff notification & queue sync WebSocket."""
    staff = authenticate_staff_websocket(websocket)
    if staff is None:
        await websocket.close(code=1008, reason="Staff authentication required")
        return

    await staff_ws_hub.connect(websocket)
    try:
        await websocket.send_json(
            {
                "type": "connected",
                "username": staff["username"],
                "role": staff["role"],
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )
        while True:
            msg = await websocket.receive_text()
            if msg.strip().lower() == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        staff_ws_hub.disconnect(websocket)
    except Exception:
        staff_ws_hub.disconnect(websocket)


@router.get("/me")
async def staff_me(request: Request) -> dict[str, Any]:
    """Return profile and permissions for the currently authenticated staff member."""
    staff = _authenticate_staff(request, require_write=False)
    settings = get_settings()
    return {
        "username": staff["username"],
        "role": staff["role"],
        "can_write": staff["role"] != "viewer",
        "institute_name": settings.INSTITUTE_NAME,
        "assistant_name": settings.ASSISTANT_NAME,
        "support_hours": settings.INSTITUTE_SUPPORT_HOURS,
    }


@router.post("/login")
async def staff_login(payload: StaffLoginRequest, request: Request) -> dict[str, Any]:
    role = check_credentials(payload.username, payload.password)
    if role is None:
        raise HTTPException(status_code=401, detail="Invalid username or password")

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
    q: str | None = None,
    needs_reply: bool = False,
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """List conversations for the Staff Handoff Inbox (referred/waiting chats shown first)."""
    _authenticate_staff(request, require_write=False)

    # Fetch overall status & channel counts for queue badges
    status_count_rows = (
        await db.execute(
            select(Conversation.status, func.count(Conversation.id)).group_by(Conversation.status)
        )
    ).all()
    counts_by_status = {"human": 0, "bot": 0, "closed": 0}
    for st, cnt in status_count_rows:
        counts_by_status[str(st)] = int(cnt or 0)

    channel_count_rows = (
        await db.execute(
            select(Conversation.channel, func.count(Conversation.id)).group_by(Conversation.channel)
        )
    ).all()
    counts_by_channel = {"whatsapp": 0, "web": 0}
    for ch, cnt in channel_count_rows:
        counts_by_channel[str(ch)] = int(cnt or 0)

    # Compute exact needs_reply count across all human conversations
    all_human_ids = (
        await db.execute(select(Conversation.id).where(Conversation.status == "human"))
    ).scalars().all()
    total_needs_reply = 0
    if all_human_ids:
        latest_pub_subq = (
            select(Message.conversation_id, func.max(Message.id).label("max_id"))
            .where(Message.conversation_id.in_(all_human_ids), Message.is_private.is_(False))
            .group_by(Message.conversation_id)
            .subquery()
        )
        latest_pub_senders = {
            row[0]: row[1]
            for row in (
                await db.execute(
                    select(Message.conversation_id, Message.sender).join(
                        latest_pub_subq, Message.id == latest_pub_subq.c.max_id
                    )
                )
            ).all()
        }
        for cid in all_human_ids:
            if latest_pub_senders.get(cid) != "staff":
                total_needs_reply += 1

    # Query conversations with contact
    capped_limit = min(max(limit, 1), 200)
    stmt = (
        select(Conversation, Contact)
        .join(Contact, Conversation.contact_id == Contact.id)
        .order_by(desc(Conversation.last_inbound_at), desc(Conversation.created_at))
    )
    if status and status != "all":
        stmt = stmt.where(Conversation.status == status)
    if channel and channel != "all":
        stmt = stmt.where(Conversation.channel == channel)

    # If text search or needs_reply is active, inspect up to 200 recent conversations before slicing
    fetch_limit = 200 if (q or needs_reply) else capped_limit
    rows = (await db.execute(stmt.limit(fetch_limit))).all()

    conv_ids = [conv.id for conv, _ in rows]
    contact_ids = list({contact.id for _, contact in rows})

    # Batch-fetch message counts, last message, last public sender, open tickets, and best lead
    msg_counts: dict[uuid.UUID, int] = {}
    last_msgs: dict[uuid.UUID, Message] = {}
    last_pub_senders: dict[uuid.UUID, str] = {}
    open_ticket_counts: dict[uuid.UUID, int] = {}
    contact_leads: dict[uuid.UUID, tuple[Lead, str | None]] = {}

    if conv_ids:
        for cid, cnt in (
            await db.execute(
                select(Message.conversation_id, func.count(Message.id))
                .where(Message.conversation_id.in_(conv_ids))
                .group_by(Message.conversation_id)
            )
        ).all():
            msg_counts[cid] = int(cnt or 0)

        last_msg_subq = (
            select(Message.conversation_id, func.max(Message.id).label("max_id"))
            .where(Message.conversation_id.in_(conv_ids))
            .group_by(Message.conversation_id)
            .subquery()
        )
        for m in (
            await db.execute(select(Message).join(last_msg_subq, Message.id == last_msg_subq.c.max_id))
        ).scalars().all():
            last_msgs[m.conversation_id] = m

        pub_msg_subq = (
            select(Message.conversation_id, func.max(Message.id).label("max_id"))
            .where(Message.conversation_id.in_(conv_ids), Message.is_private.is_(False))
            .group_by(Message.conversation_id)
            .subquery()
        )
        for cid, sender in (
            await db.execute(
                select(Message.conversation_id, Message.sender).join(
                    pub_msg_subq, Message.id == pub_msg_subq.c.max_id
                )
            )
        ).all():
            last_pub_senders[cid] = sender

        for cid, cnt in (
            await db.execute(
                select(Ticket.conversation_id, func.count(Ticket.id))
                .where(
                    Ticket.conversation_id.in_(conv_ids),
                    Ticket.status.in_(("open", "in_progress")),
                )
                .group_by(Ticket.conversation_id)
            )
        ).all():
            open_ticket_counts[cid] = int(cnt or 0)

    if contact_ids:
        lead_rows = (
            await db.execute(
                select(Lead, Course.name)
                .outerjoin(Course, Lead.course_id == Course.id)
                .where(Lead.contact_id.in_(contact_ids))
            )
        ).all()
        for ld, cname in lead_rows:
            prev = contact_leads.get(ld.contact_id)
            if prev is None or _LEAD_SCORE_RANK.get(ld.score or "", 0) > _LEAD_SCORE_RANK.get(
                prev[0].score or "", 0
            ):
                contact_leads[ld.contact_id] = (ld, cname)

    search_term = (q or "").strip().lower()
    items: list[dict[str, Any]] = []

    for conv, contact in rows:
        last_msg = last_msgs.get(conv.id)
        last_pub_sender = last_pub_senders.get(conv.id)
        is_waiting = conv.status == "human" and last_pub_sender != "staff"

        if needs_reply and not is_waiting:
            continue

        best_lead_tuple = contact_leads.get(contact.id)
        best_lead = best_lead_tuple[0] if best_lead_tuple else None
        best_course = best_lead_tuple[1] if best_lead_tuple else None

        preview_text = (last_msg.body or "")[:160] if last_msg else ""

        if search_term:
            haystack = " ".join(
                filter(
                    None,
                    [
                        contact.full_name,
                        contact.phone_e164,
                        contact.email,
                        conv.handoff_reason,
                        conv.handoff_summary,
                        preview_text,
                        best_course,
                    ],
                )
            ).lower()
            if search_term not in haystack:
                continue

        last_activity_dt = (
            (last_msg.created_at if last_msg and last_msg.created_at else None)
            or conv.last_inbound_at
            or conv.created_at
        )

        items.append(
            {
                "id": str(conv.id),
                "contact_id": str(contact.id),
                "contact_name": contact.full_name or "Student",
                "phone_e164": contact.phone_e164,
                "phone_verified": contact.phone_verified_at is not None,
                "wa_bsuid": contact.wa_bsuid,
                "opted_out": contact.opted_out_at is not None,
                "channel": conv.channel,
                "status": conv.status,
                "needs_reply": is_waiting,
                "handoff_reason": conv.handoff_reason,
                "handoff_summary": conv.handoff_summary,
                "open_tickets_count": open_ticket_counts.get(conv.id, 0),
                "lead_score": best_lead.score if best_lead else None,
                "lead_stage": best_lead.stage if best_lead else None,
                "course_name": best_course,
                "message_count": msg_counts.get(conv.id, 0),
                "last_message": preview_text,
                "last_sender": last_msg.sender if last_msg else None,
                "last_message_at": last_activity_dt.isoformat() if last_activity_dt else None,
                "last_inbound_at": conv.last_inbound_at.isoformat() if conv.last_inbound_at else None,
                "created_at": conv.created_at.isoformat() if conv.created_at else None,
            }
        )

    # Sort waiting referred chats first, then other human chats, then bot, then closed
    def _sort_key(item: dict[str, Any]) -> tuple[int, str]:
        if item["status"] == "human" and item["needs_reply"]:
            rank = 0
        elif item["status"] == "human":
            rank = 1
        elif item["status"] == "bot":
            rank = 2
        else:
            rank = 3
        return (rank, "")

    # Preserve recency ordering inside each rank bucket (Python sort is stable)
    items.sort(key=_sort_key)
    items = items[:capped_limit]

    total_all = sum(counts_by_status.values())
    return {
        "conversations": items,
        "total": len(items),
        "counts": {
            "all": total_all,
            "human": counts_by_status["human"],
            "needs_reply": total_needs_reply,
            "bot": counts_by_status["bot"],
            "closed": counts_by_status["closed"],
            "whatsapp": counts_by_channel["whatsapp"],
            "web": counts_by_channel["web"],
        },
    }


@router.get("/conversations/{conversation_id}")
async def get_conversation_detail(
    conversation_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Fetch full message history, contact profile, leads, bookings, enrolments, and tickets."""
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

    lead_rows = (
        await db.execute(
            select(Lead, Course.name, Course.code)
            .outerjoin(Course, Lead.course_id == Course.id)
            .where(Lead.contact_id == conv.contact_id)
            .order_by(Lead.updated_at.desc())
        )
    ).all()

    tickets = (
        await db.execute(
            select(Ticket)
            .where(Ticket.conversation_id == conv.id)
            .order_by(Ticket.created_at.desc())
        )
    ).scalars().all()

    booking_rows = (
        await db.execute(
            select(Booking, DemoSlot, Course.name)
            .join(DemoSlot, Booking.slot_id == DemoSlot.id)
            .join(Course, DemoSlot.course_id == Course.id)
            .where(Booking.contact_id == conv.contact_id)
            .order_by(DemoSlot.starts_at.desc())
        )
    ).all()

    enrolment_rows = (
        await db.execute(
            select(Enrolment, Batch, Course.name)
            .join(Batch, Enrolment.batch_id == Batch.id)
            .join(Course, Batch.course_id == Course.id)
            .where(Enrolment.contact_id == conv.contact_id)
            .order_by(Enrolment.created_at.desc())
        )
    ).all()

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
            "wa_bsuid": contact.wa_bsuid if contact else None,
            "preferred_language": contact.preferred_language if contact else None,
            "marketing_opt_in": bool(contact and contact.marketing_opt_in),
            "opted_out": bool(contact and contact.opted_out_at is not None),
            "followup_count": int(contact.followup_count) if contact else 0,
            "created_at": contact.created_at.isoformat() if (contact and contact.created_at) else None,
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
                "course_id": str(ld.course_id) if ld.course_id else None,
                "course_name": cname,
                "course_code": ccode,
                "stage": ld.stage,
                "score": ld.score,
                "city": ld.city,
                "education_level": ld.education_level,
                "preferred_time": ld.preferred_time,
                "source": ld.source,
                "owner_staff": ld.owner_staff,
                "consent_recorded": ld.consent_at is not None,
                "updated_at": ld.updated_at.isoformat() if ld.updated_at else None,
            }
            for ld, cname, ccode in lead_rows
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
        "bookings": [
            {
                "id": str(bk.id),
                "attendee_name": bk.attendee_name,
                "status": bk.status,
                "course_name": cname,
                "starts_at_utc": ensure_utc(slot.starts_at).isoformat(),
                "starts_at_pkt": format_pkt(slot.starts_at),
                "meet_link": slot.meet_link,
                "campus_address": slot.campus_address,
            }
            for bk, slot, cname in booking_rows
        ],
        "enrolments": [
            {
                "id": str(enr.id),
                "student_code": enr.student_code,
                "status": enr.status,
                "fee_due": float(enr.fee_due or 0),
                "course_name": cname,
                "batch_name": batch.name,
                "schedule": batch.schedule,
            }
            for enr, batch, cname in enrolment_rows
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
    await staff_ws_hub.broadcast(
        {"type": "conversation_updated", "conversation_id": str(conv.id), "status": conv.status}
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
            target = whatsapp_target_for_contact(contact)
            if target:
                delivery = await get_waha_client().send_text(target, msg.body or "")
            else:
                delivery = {"ok": False, "channel": "whatsapp", "error": "No WhatsApp chat target found"}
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

    await staff_ws_hub.broadcast(
        {
            "type": "conversation_updated",
            "conversation_id": str(conv.id),
            "status": conv.status,
            "message_id": msg.id,
        }
    )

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

    if req.resolve_tickets:
        await db.execute(
            update(Ticket)
            .where(Ticket.conversation_id == conv.id, Ticket.status.in_(("open", "in_progress")))
            .values(status="resolved")
        )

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
            data={
                "previous_status": prev_status,
                "new_status": new_status,
                "resolve_tickets": req.resolve_tickets,
            },
        )
    )
    await db.commit()

    await ws_hub.broadcast(
        str(conv.id),
        {"type": "status", "status": new_status},
    )
    await staff_ws_hub.broadcast(
        {"type": "conversation_updated", "conversation_id": str(conv.id), "status": conv.status}
    )
    return {
        "ok": True,
        "conversation_id": str(conv.id),
        "status": conv.status,
        "returned_to_bot": req.return_to_bot,
    }


@router.patch("/tickets/{ticket_id}")
async def update_ticket(
    ticket_id: str,
    payload: TicketUpdateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Update a support/handoff ticket status from the staff workspace."""
    staff = _authenticate_staff(request, require_write=True)
    tk_uuid = _parse_uuid(ticket_id, label="ticket_id")
    ticket = await db.get(Ticket, tk_uuid)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")

    prev_status = ticket.status
    ticket.status = payload.status
    db.add(
        AuditLog(
            actor=f"staff:{staff['username']}",
            action="ticket_status_update",
            entity="ticket",
            entity_id=str(ticket.id),
            data={"previous_status": prev_status, "new_status": payload.status},
        )
    )
    await db.commit()

    await staff_ws_hub.broadcast(
        {"type": "conversation_updated", "conversation_id": str(ticket.conversation_id)}
    )
    return {
        "ok": True,
        "ticket": {
            "id": str(ticket.id),
            "conversation_id": str(ticket.conversation_id),
            "category": ticket.category,
            "summary": ticket.summary,
            "status": ticket.status,
        },
    }


@router.get("/leads")
async def list_leads(
    request: Request,
    stage: str | None = None,
    score: str | None = None,
    q: str | None = None,
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """List admissions leads with contact, course, and linked conversation for CRM triage."""
    _authenticate_staff(request, require_write=False)

    stmt = (
        select(Lead, Contact, Course.name, Course.code)
        .join(Contact, Lead.contact_id == Contact.id)
        .outerjoin(Course, Lead.course_id == Course.id)
        .order_by(desc(Lead.updated_at), desc(Lead.created_at))
    )
    if stage and stage != "all":
        stmt = stmt.where(Lead.stage == stage)
    if score and score != "all":
        stmt = stmt.where(Lead.score == score)

    capped = min(max(limit, 1), 200)
    rows = (await db.execute(stmt.limit(200 if q else capped))).all()

    contact_ids = list({c.id for _, c, _, _ in rows})
    latest_conv_by_contact: dict[uuid.UUID, tuple[str, str]] = {}
    if contact_ids:
        conv_rows = (
            await db.execute(
                select(Conversation.id, Conversation.contact_id, Conversation.channel)
                .where(Conversation.contact_id.in_(contact_ids))
                .order_by(desc(Conversation.last_inbound_at), desc(Conversation.created_at))
            )
        ).all()
        for cid, ct_id, ch in conv_rows:
            if ct_id not in latest_conv_by_contact:
                latest_conv_by_contact[ct_id] = (str(cid), ch)

    search_term = (q or "").strip().lower()
    items: list[dict[str, Any]] = []
    for ld, ct, cname, ccode in rows:
        if search_term:
            haystack = " ".join(
                filter(
                    None,
                    [ct.full_name, ct.phone_e164, ct.email, cname, ccode, ld.city, ld.source],
                )
            ).lower()
            if search_term not in haystack:
                continue

        conv_info = latest_conv_by_contact.get(ct.id)
        items.append(
            {
                "id": str(ld.id),
                "contact_id": str(ct.id),
                "contact_name": ct.full_name or "Student",
                "phone_e164": ct.phone_e164,
                "phone_verified": ct.phone_verified_at is not None,
                "course_id": str(ld.course_id) if ld.course_id else None,
                "course_name": cname,
                "course_code": ccode,
                "stage": ld.stage,
                "score": ld.score or "cold",
                "city": ld.city,
                "education_level": ld.education_level,
                "preferred_time": ld.preferred_time,
                "source": ld.source,
                "owner_staff": ld.owner_staff,
                "consent_recorded": ld.consent_at is not None,
                "conversation_id": conv_info[0] if conv_info else None,
                "channel": conv_info[1] if conv_info else None,
                "created_at": ld.created_at.isoformat() if ld.created_at else None,
                "updated_at": ld.updated_at.isoformat() if ld.updated_at else None,
            }
        )

    return {"leads": items[:capped], "total": len(items[:capped])}


@router.patch("/leads/{lead_id}")
async def update_lead(
    lead_id: str,
    payload: LeadUpdateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Update lead stage, score, or owner from the dashboard."""
    staff = _authenticate_staff(request, require_write=True)
    ld_uuid = _parse_uuid(lead_id, label="lead_id")
    lead = await db.get(Lead, ld_uuid)
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")

    changes: dict[str, Any] = {}
    if payload.stage is not None and payload.stage != lead.stage:
        changes["stage"] = {"from": lead.stage, "to": payload.stage}
        lead.stage = payload.stage
    if payload.score is not None and payload.score != lead.score:
        changes["score"] = {"from": lead.score, "to": payload.score}
        lead.score = payload.score
    if payload.owner_staff is not None:
        clean_owner = payload.owner_staff.strip() or None
        if clean_owner != lead.owner_staff:
            changes["owner_staff"] = {"from": lead.owner_staff, "to": clean_owner}
            lead.owner_staff = clean_owner

    lead.updated_at = datetime.now(timezone.utc)
    if changes:
        db.add(
            AuditLog(
                actor=f"staff:{staff['username']}",
                action="lead_update",
                entity="lead",
                entity_id=str(lead.id),
                data=changes,
            )
        )
    await db.commit()

    return {
        "ok": True,
        "lead": {
            "id": str(lead.id),
            "stage": lead.stage,
            "score": lead.score,
            "owner_staff": lead.owner_staff,
            "updated_at": lead.updated_at.isoformat() if lead.updated_at else None,
        },
    }


@router.get("/bookings")
async def list_bookings(
    request: Request,
    status: str | None = None,
    upcoming_only: bool = False,
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """List demo class bookings with PKT schedules and Jitsi links."""
    _authenticate_staff(request, require_write=False)

    stmt = (
        select(Booking, DemoSlot, Course.name, Contact)
        .join(DemoSlot, Booking.slot_id == DemoSlot.id)
        .join(Course, DemoSlot.course_id == Course.id)
        .join(Contact, Booking.contact_id == Contact.id)
        .order_by(desc(DemoSlot.starts_at))
    )
    if status and status != "all":
        stmt = stmt.where(Booking.status == status)
    if upcoming_only:
        stmt = stmt.where(DemoSlot.starts_at >= datetime.now(timezone.utc))

    capped = min(max(limit, 1), 200)
    rows = (await db.execute(stmt.limit(capped))).all()

    contact_ids = list({ct.id for _, _, _, ct in rows})
    latest_conv: dict[uuid.UUID, str] = {}
    if contact_ids:
        for cid, ct_id in (
            await db.execute(
                select(Conversation.id, Conversation.contact_id)
                .where(Conversation.contact_id.in_(contact_ids))
                .order_by(desc(Conversation.last_inbound_at), desc(Conversation.created_at))
            )
        ).all():
            if ct_id not in latest_conv:
                latest_conv[ct_id] = str(cid)

    items = [
        {
            "id": str(bk.id),
            "attendee_name": bk.attendee_name,
            "contact_name": ct.full_name or bk.attendee_name,
            "phone_e164": ct.phone_e164,
            "course_name": cname,
            "status": bk.status,
            "starts_at_utc": ensure_utc(slot.starts_at).isoformat(),
            "starts_at_pkt": format_pkt(slot.starts_at),
            "duration_min": int(slot.duration_min),
            "meet_link": slot.meet_link,
            "campus_address": slot.campus_address,
            "conversation_id": latest_conv.get(ct.id),
            "created_at": bk.created_at.isoformat() if bk.created_at else None,
        }
        for bk, slot, cname, ct in rows
    ]
    return {"bookings": items, "total": len(items)}


@router.patch("/bookings/{booking_id}")
async def update_booking_status(
    booking_id: str,
    payload: BookingUpdateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Mark a demo booking as attended, no_show, confirmed, or cancelled."""
    staff = _authenticate_staff(request, require_write=True)
    bk_uuid = _parse_uuid(booking_id, label="booking_id")
    booking = await db.get(Booking, bk_uuid)
    if booking is None:
        raise HTTPException(status_code=404, detail="Booking not found")

    prev_status = booking.status
    if prev_status == payload.status:
        return {"ok": True, "booking": {"id": str(booking.id), "status": booking.status}}

    slot = await db.get(DemoSlot, booking.slot_id)
    if prev_status == "confirmed" and payload.status == "cancelled" and slot is not None:
        await db.execute(
            update(DemoSlot)
            .where(DemoSlot.id == slot.id)
            .values(booked=case((DemoSlot.booked > 0, DemoSlot.booked - 1), else_=0))
        )
    elif prev_status == "cancelled" and payload.status == "confirmed" and slot is not None:
        upd = await db.execute(
            update(DemoSlot)
            .where(DemoSlot.id == slot.id, DemoSlot.booked < DemoSlot.capacity)
            .values(booked=DemoSlot.booked + 1)
        )
        if (upd.rowcount or 0) != 1:
            raise HTTPException(status_code=409, detail="Demo slot is full; cannot re-confirm booking")

    booking.status = payload.status

    if payload.status == "attended" and slot is not None:
        lead = (
            await db.execute(
                select(Lead).where(
                    Lead.contact_id == booking.contact_id,
                    Lead.course_id == slot.course_id,
                )
            )
        ).scalar_one_or_none()
        if lead is not None and lead.stage not in ("enrolled",):
            lead.stage = "attended"
            lead.updated_at = datetime.now(timezone.utc)

    db.add(
        AuditLog(
            actor=f"staff:{staff['username']}",
            action="booking_status_update",
            entity="booking",
            entity_id=str(booking.id),
            data={"previous_status": prev_status, "new_status": payload.status},
        )
    )
    await db.commit()
    return {"ok": True, "booking": {"id": str(booking.id), "status": booking.status}}


@router.get("/kb")
async def list_kb_documents(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """List Knowledge Base documents for quick reference in the dashboard."""
    _authenticate_staff(request, require_write=False)
    docs = (
        await db.execute(select(KBDocument).order_by(desc(KBDocument.created_at)).limit(100))
    ).scalars().all()
    return {
        "documents": [
            {
                "id": str(d.id),
                "title": d.title,
                "body": d.body,
                "owner": d.owner,
                "version": d.version,
                "active": bool(d.active),
                "created_at": d.created_at.isoformat() if d.created_at else None,
            }
            for d in docs
        ]
    }


@router.post("/kb")
async def create_kb_document(
    payload: KBQuickAddRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Publish a new FAQ/policy document to the Knowledge Base and index chunks immediately."""
    staff = _authenticate_staff(request, require_write=True)
    owner = (payload.owner or "").strip() or f"Staff ({staff['username']})"

    doc = await ingest_document(
        db,
        title=payload.title,
        body=payload.body,
        owner=owner,
        version=1,
        active=True,
        commit=False,
    )
    db.add(
        AuditLog(
            actor=f"staff:{staff['username']}",
            action="kb_document_create",
            entity="kb_document",
            entity_id=str(doc.id),
            data={"title": doc.title, "owner": doc.owner},
        )
    )
    await db.commit()
    return {
        "ok": True,
        "document": {
            "id": str(doc.id),
            "title": doc.title,
            "owner": doc.owner,
            "version": doc.version,
            "active": doc.active,
        },
    }
