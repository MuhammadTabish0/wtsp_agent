"""Human handoff tool (M8).

Sets conversation.status = 'human', writes a private staff summary message & ticket,
notifies staff, and returns a polite student-facing confirmation with support hours.
Once status == 'human', the AI MUST remain completely silent until staff return/resolve.
"""

from __future__ import annotations

import logging

from sqlalchemy import select

from app.config import get_settings
from app.db.models import Conversation, Message, Ticket
from app.tools.registry import ToolContext, ToolResult

logger = logging.getLogger(__name__)


async def handoff_to_human(
    ctx: ToolContext,
    reason: str,
    summary: str,
) -> ToolResult:
    """Hand over the conversation to a human counsellor/staff member."""
    settings = get_settings()
    clean_reason = (reason or "student_request").strip()
    clean_summary = (summary or "Student requested assistance from a staff member.").strip()

    conversation: Conversation | None = None
    if ctx.conversation_id is not None:
        res = await ctx.db.execute(
            select(Conversation).where(
                Conversation.id == ctx.conversation_id,
                Conversation.contact_id == ctx.contact_id,
            )
        )
        conversation = res.scalar_one_or_none()

    if conversation is None:
        res = await ctx.db.execute(
            select(Conversation)
            .where(Conversation.contact_id == ctx.contact_id)
            .order_by(Conversation.created_at.desc())
            .limit(1)
        )
        conversation = res.scalar_one_or_none()

    if conversation is None:
        conversation = Conversation(
            contact_id=ctx.contact_id,
            channel=ctx.channel if ctx.channel in ("whatsapp", "web") else "web",
            status="human",
        )
        ctx.db.add(conversation)
        await ctx.db.flush()

    conversation.status = "human"
    conversation.handoff_reason = clean_reason
    conversation.handoff_summary = clean_summary

    # Private staff summary note (visible in Staff Inbox, not sent to student)
    staff_note = Message(
        conversation_id=conversation.id,
        sender="system",
        body=f"[AI Handoff | Reason: {clean_reason}]\n{clean_summary}",
        is_private=True,
    )
    ctx.db.add(staff_note)

    # Track handoff in tickets table for staff follow-up
    ticket = Ticket(
        conversation_id=conversation.id,
        category=f"handoff:{clean_reason[:60]}",
        summary=clean_summary,
        status="open",
    )
    ctx.db.add(ticket)

    await ctx.db.commit()

    if ctx.notify_staff_fn is not None:
        try:
            await ctx.notify_staff_fn(
                "handoff",
                {
                    "conversation_id": str(conversation.id),
                    "contact_id": str(ctx.contact_id),
                    "ticket_id": str(ticket.id),
                    "channel": conversation.channel,
                    "reason": clean_reason,
                    "summary": clean_summary,
                },
            )
        except Exception as exc:
            logger.warning("Failed to notify staff on handoff: %s", exc)

    support_hours = settings.INSTITUTE_SUPPORT_HOURS
    student_message = (
        f"I have handed your conversation over to a member of the {settings.INSTITUTE_NAME} "
        f"team. A counsellor will reply to you here during our support hours ({support_hours})."
    )

    return ToolResult(
        ok=True,
        data={
            "conversation_id": str(conversation.id),
            "ticket_id": str(ticket.id),
            "status": "human",
            "reason": clean_reason,
            "summary": clean_summary,
            "support_hours": support_hours,
            "student_message": student_message,
        },
    )
