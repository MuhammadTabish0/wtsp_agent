"""Built-in zero-cost Analytics & Quality Reporting API (M11)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.auth import require_staff
from app.config import get_settings
from app.db.models import Booking, Conversation, Course, Enrolment, Lead, Message
from app.db.session import get_db

router = APIRouter(
    prefix="/api/analytics",
    tags=["analytics"],
    dependencies=[Depends(require_staff)],
)


def _safe_pct(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round((numerator / denominator) * 100.0, 2)


@router.get("/summary")
async def get_analytics_summary(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """Return conversion funnel, handoff rate, unanswered questions, latency, and $0.00 cost metrics."""
    settings = get_settings()

    # 1. Funnel counts
    total_conversations = int(
        (await db.execute(select(func.count(Conversation.id)))).scalar_one() or 0
    )
    total_leads = int((await db.execute(select(func.count(Lead.id)))).scalar_one() or 0)
    demos_booked = int(
        (
            await db.execute(
                select(func.count(Booking.id)).where(
                    Booking.status.in_(("confirmed", "attended", "no_show"))
                )
            )
        ).scalar_one()
        or 0
    )
    demos_attended = int(
        (
            await db.execute(
                select(func.count(Booking.id)).where(Booking.status == "attended")
            )
        ).scalar_one()
        or 0
    )
    total_enrolled = int((await db.execute(select(func.count(Enrolment.id)))).scalar_one() or 0)

    # 2. Handoff rate
    handed_off_count = int(
        (
            await db.execute(
                select(func.count(Conversation.id)).where(
                    or_(
                        Conversation.status == "human",
                        Conversation.handoff_reason.is_not(None),
                    )
                )
            )
        ).scalar_one()
        or 0
    )
    handoff_rate_pct = _safe_pct(handed_off_count, total_conversations)

    # 3. Unanswered questions (handoffs due to missing KB / unknown answer)
    unanswered_filter = or_(
        func.lower(Conversation.handoff_reason).like("%unknown%"),
        func.lower(Conversation.handoff_reason).like("%unanswered%"),
        func.lower(Conversation.handoff_reason).like("%not_found%"),
        func.lower(Conversation.handoff_reason).like("%not in%"),
        func.lower(Conversation.handoff_reason).like("%missing%"),
        func.lower(Conversation.handoff_reason).like("%knowledge%"),
    )
    unanswered_rows = (
        await db.execute(
            select(Conversation)
            .where(Conversation.handoff_reason.is_not(None), unanswered_filter)
            .order_by(Conversation.created_at.desc())
            .limit(20)
        )
    ).scalars().all()
    unanswered_questions_count = int(
        (
            await db.execute(
                select(func.count(Conversation.id)).where(
                    Conversation.handoff_reason.is_not(None), unanswered_filter
                )
            )
        ).scalar_one()
        or 0
    )

    # 4. Average AI reply latency (ms)
    avg_latency = (
        await db.execute(
            select(func.avg(Message.latency_ms)).where(
                Message.sender == "ai", Message.latency_ms.is_not(None)
            )
        )
    ).scalar_one()
    avg_reply_latency_ms = round(float(avg_latency), 2) if avg_latency is not None else 0.0

    # 5. $0.00 cost & free-tier quota utilization
    token_row = (
        await db.execute(
            select(
                func.count(Message.id),
                func.coalesce(func.sum(Message.input_tokens), 0),
                func.coalesce(func.sum(Message.output_tokens), 0),
            ).where(Message.sender == "ai")
        )
    ).one()
    total_ai_replies = int(token_row[0] or 0)
    total_input_tokens = int(token_row[1] or 0)
    total_output_tokens = int(token_row[2] or 0)

    today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    calls_today = int(
        (
            await db.execute(
                select(func.count(Message.id)).where(
                    Message.sender == "ai",
                    Message.created_at >= today_start,
                )
            )
        ).scalar_one()
        or 0
    )

    provider_rows = (
        await db.execute(
            select(
                func.coalesce(Message.provider, "unknown"),
                func.count(Message.id),
                func.coalesce(func.sum(Message.input_tokens), 0),
                func.coalesce(func.sum(Message.output_tokens), 0),
            )
            .where(Message.sender == "ai")
            .group_by(Message.provider)
        )
    ).all()
    providers_breakdown = [
        {
            "provider": str(p),
            "replies": int(cnt or 0),
            "input_tokens": int(in_tok or 0),
            "output_tokens": int(out_tok or 0),
            "cost_usd": 0.0,
        }
        for p, cnt, in_tok, out_tok in provider_rows
    ]

    # 6. Lead breakdown by course & source
    lead_by_source_rows = (
        await db.execute(
            select(func.coalesce(Lead.source, "direct"), func.count(Lead.id)).group_by(Lead.source)
        )
    ).all()
    lead_by_course_rows = (
        await db.execute(
            select(Course.name, func.count(Lead.id))
            .join(Course, Lead.course_id == Course.id)
            .group_by(Course.name)
        )
    ).all()

    daily_limit = max(1, int(settings.DAILY_LLM_CALL_LIMIT))

    return {
        "funnel": {
            "conversations": total_conversations,
            "leads": total_leads,
            "demos_booked": demos_booked,
            "attended": demos_attended,
            "enrolled": total_enrolled,
            "lead_conversion_pct": _safe_pct(total_leads, total_conversations),
            "demo_booking_pct": _safe_pct(demos_booked, total_leads),
            "attendance_pct": _safe_pct(demos_attended, demos_booked),
            "enrolment_pct": _safe_pct(total_enrolled, max(demos_attended, total_leads)),
        },
        "quality": {
            "handed_off_conversations": handed_off_count,
            "handoff_rate_pct": handoff_rate_pct,
            "self_serve_rate_pct": round(100.0 - handoff_rate_pct, 2) if total_conversations else 0.0,
            "unanswered_questions_count": unanswered_questions_count,
            "recent_unanswered": [
                {
                    "conversation_id": str(c.id),
                    "reason": c.handoff_reason,
                    "summary": c.handoff_summary,
                    "created_at": c.created_at.isoformat() if c.created_at else None,
                }
                for c in unanswered_rows
            ],
            "avg_reply_latency_ms": avg_reply_latency_ms,
        },
        "cost_tracking": {
            "total_cost_usd": 0.0,
            "whatsapp_cost_usd": 0.0,
            "ai_cost_usd": 0.0,
            "hosting_cost_usd": 0.0,
            "cost_label": "$0.00 (100% Zero-Cost Free Tier & Self-Hosted)",
            "total_ai_replies": total_ai_replies,
            "total_input_tokens": total_input_tokens,
            "total_output_tokens": total_output_tokens,
            "calls_today": calls_today,
            "daily_free_tier_limit": daily_limit,
            "quota_utilization_pct": _safe_pct(calls_today, daily_limit),
            "providers": providers_breakdown,
        },
        "breakdowns": {
            "leads_by_source": {str(src): int(cnt) for src, cnt in lead_by_source_rows},
            "leads_by_course": {str(name): int(cnt) for name, cnt in lead_by_course_rows},
        },
    }
