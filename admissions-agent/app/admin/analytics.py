"""Built-in zero-cost Analytics & Quality Reporting API (M11)."""

from __future__ import annotations

import math
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.auth import require_staff
from app.config import get_settings
from app.db.models import Booking, Contact, Conversation, Course, DemoSlot, Enrolment, Lead, Message, Ticket
from app.db.session import get_db
from app.tools.booking import ensure_utc, get_pkt_tz

router = APIRouter(
    prefix="/api/analytics",
    tags=["analytics"],
    dependencies=[Depends(require_staff)],
)


def _safe_pct(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round((numerator / denominator) * 100.0, 2)


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return round(sorted_vals[low], 2)
    weight = rank - low
    return round(sorted_vals[low] * (1 - weight) + sorted_vals[high] * weight, 2)


def _pkt_day_key(dt: datetime | None, pkt_tz: Any) -> str | None:
    if dt is None:
        return None
    return ensure_utc(dt).astimezone(pkt_tz).strftime("%Y-%m-%d")


@router.get("/summary")
async def get_analytics_summary(
    days: int | None = Query(default=None, ge=0, le=365),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return conversion funnel, handoff rate, trends, queue snapshot, latency, and $0.00 cost metrics."""
    settings = get_settings()
    now_utc = datetime.now(timezone.utc)
    pkt_tz = get_pkt_tz()

    period_days = days if (days is not None and days > 0) else None
    cutoff_utc: datetime | None = (
        now_utc - timedelta(days=period_days) if period_days is not None else None
    )

    # 1. Funnel counts (optionally scoped to period_days)
    conv_stmt = select(func.count(Conversation.id))
    lead_stmt = select(func.count(Lead.id))
    booked_stmt = select(func.count(Booking.id)).where(
        Booking.status.in_(("confirmed", "attended", "no_show"))
    )
    attended_stmt = select(func.count(Booking.id)).where(Booking.status == "attended")
    enrol_stmt = select(func.count(Enrolment.id))

    if cutoff_utc is not None:
        conv_stmt = conv_stmt.where(Conversation.created_at >= cutoff_utc)
        lead_stmt = lead_stmt.where(Lead.created_at >= cutoff_utc)
        booked_stmt = booked_stmt.where(Booking.created_at >= cutoff_utc)
        attended_stmt = attended_stmt.where(Booking.created_at >= cutoff_utc)
        enrol_stmt = enrol_stmt.where(Enrolment.created_at >= cutoff_utc)

    total_conversations = int((await db.execute(conv_stmt)).scalar_one() or 0)
    total_leads = int((await db.execute(lead_stmt)).scalar_one() or 0)
    demos_booked = int((await db.execute(booked_stmt)).scalar_one() or 0)
    demos_attended = int((await db.execute(attended_stmt)).scalar_one() or 0)
    total_enrolled = int((await db.execute(enrol_stmt)).scalar_one() or 0)

    # 2. Handoff rate & reasons
    handoff_cond = or_(
        Conversation.status == "human",
        Conversation.handoff_reason.is_not(None),
    )
    handoff_stmt = select(func.count(Conversation.id)).where(handoff_cond)
    if cutoff_utc is not None:
        handoff_stmt = handoff_stmt.where(Conversation.created_at >= cutoff_utc)
    handed_off_count = int((await db.execute(handoff_stmt)).scalar_one() or 0)
    handoff_rate_pct = _safe_pct(handed_off_count, total_conversations)

    reason_stmt = (
        select(Conversation.handoff_reason, func.count(Conversation.id))
        .where(Conversation.handoff_reason.is_not(None))
        .group_by(Conversation.handoff_reason)
    )
    if cutoff_utc is not None:
        reason_stmt = reason_stmt.where(Conversation.created_at >= cutoff_utc)
    reason_rows = (await db.execute(reason_stmt)).all()
    reason_counter: Counter[str] = Counter()
    for raw_reason, cnt in reason_rows:
        cleaned = (str(raw_reason or "").strip() or "staff_requested").lower()
        reason_counter[cleaned] += int(cnt or 0)
    handoff_reasons = [
        {"reason": r, "count": c} for r, c in reason_counter.most_common(8)
    ]

    # 3. Unanswered questions (handoffs due to missing KB / unknown answer)
    unanswered_filter = or_(
        func.lower(Conversation.handoff_reason).like("%unknown%"),
        func.lower(Conversation.handoff_reason).like("%unanswered%"),
        func.lower(Conversation.handoff_reason).like("%not_found%"),
        func.lower(Conversation.handoff_reason).like("%not in%"),
        func.lower(Conversation.handoff_reason).like("%missing%"),
        func.lower(Conversation.handoff_reason).like("%knowledge%"),
    )
    unanswered_rows_stmt = (
        select(Conversation, Contact.full_name)
        .join(Contact, Conversation.contact_id == Contact.id)
        .where(Conversation.handoff_reason.is_not(None), unanswered_filter)
        .order_by(Conversation.created_at.desc())
        .limit(20)
    )
    unanswered_count_stmt = select(func.count(Conversation.id)).where(
        Conversation.handoff_reason.is_not(None), unanswered_filter
    )
    if cutoff_utc is not None:
        unanswered_rows_stmt = unanswered_rows_stmt.where(Conversation.created_at >= cutoff_utc)
        unanswered_count_stmt = unanswered_count_stmt.where(Conversation.created_at >= cutoff_utc)

    unanswered_rows = (await db.execute(unanswered_rows_stmt)).all()
    unanswered_questions_count = int((await db.execute(unanswered_count_stmt)).scalar_one() or 0)

    # 4. AI reply latency (avg + percentiles)
    latency_stmt = select(Message.latency_ms).where(
        Message.sender == "ai", Message.latency_ms.is_not(None)
    )
    if cutoff_utc is not None:
        latency_stmt = latency_stmt.where(Message.created_at >= cutoff_utc)
    latency_values = sorted(
        float(v) for v in (await db.execute(latency_stmt)).scalars().all() if v is not None
    )
    avg_reply_latency_ms = (
        round(sum(latency_values) / len(latency_values), 2) if latency_values else 0.0
    )
    latency_percentiles = {
        "avg_ms": avg_reply_latency_ms,
        "p50_ms": _percentile(latency_values, 50),
        "p95_ms": _percentile(latency_values, 95),
        "max_ms": round(latency_values[-1], 2) if latency_values else 0.0,
        "sample_size": len(latency_values),
    }

    # 5. $0.00 cost & free-tier quota utilization
    token_stmt = select(
        func.count(Message.id),
        func.coalesce(func.sum(Message.input_tokens), 0),
        func.coalesce(func.sum(Message.output_tokens), 0),
    ).where(Message.sender == "ai")
    if cutoff_utc is not None:
        token_stmt = token_stmt.where(Message.created_at >= cutoff_utc)
    token_row = (await db.execute(token_stmt)).one()
    total_ai_replies = int(token_row[0] or 0)
    total_input_tokens = int(token_row[1] or 0)
    total_output_tokens = int(token_row[2] or 0)

    today_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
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

    provider_stmt = (
        select(
            func.coalesce(Message.provider, "unknown"),
            func.count(Message.id),
            func.coalesce(func.sum(Message.input_tokens), 0),
            func.coalesce(func.sum(Message.output_tokens), 0),
        )
        .where(Message.sender == "ai")
        .group_by(Message.provider)
    )
    if cutoff_utc is not None:
        provider_stmt = provider_stmt.where(Message.created_at >= cutoff_utc)
    provider_rows = (await db.execute(provider_stmt)).all()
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

    # 6. Channel, lead stage, lead score, course & source breakdowns
    channel_stmt = select(Conversation.channel, func.count(Conversation.id)).group_by(
        Conversation.channel
    )
    lead_by_source_stmt = select(
        func.coalesce(Lead.source, "direct"), func.count(Lead.id)
    ).group_by(Lead.source)
    lead_by_course_stmt = (
        select(Course.name, func.count(Lead.id))
        .join(Course, Lead.course_id == Course.id)
        .group_by(Course.name)
    )
    lead_by_stage_stmt = select(Lead.stage, func.count(Lead.id)).group_by(Lead.stage)
    lead_by_score_stmt = select(
        func.coalesce(Lead.score, "cold"), func.count(Lead.id)
    ).group_by(Lead.score)

    if cutoff_utc is not None:
        channel_stmt = channel_stmt.where(Conversation.created_at >= cutoff_utc)
        lead_by_source_stmt = lead_by_source_stmt.where(Lead.created_at >= cutoff_utc)
        lead_by_course_stmt = lead_by_course_stmt.where(Lead.created_at >= cutoff_utc)
        lead_by_stage_stmt = lead_by_stage_stmt.where(Lead.created_at >= cutoff_utc)
        lead_by_score_stmt = lead_by_score_stmt.where(Lead.created_at >= cutoff_utc)

    channel_map = {"whatsapp": 0, "web": 0}
    for ch, cnt in (await db.execute(channel_stmt)).all():
        channel_map[str(ch)] = int(cnt or 0)

    lead_by_source_rows = (await db.execute(lead_by_source_stmt)).all()
    lead_by_course_rows = (await db.execute(lead_by_course_stmt)).all()

    leads_by_stage = {
        "new": 0,
        "qualified": 0,
        "demo_booked": 0,
        "attended": 0,
        "enrolled": 0,
        "lost": 0,
    }
    for st, cnt in (await db.execute(lead_by_stage_stmt)).all():
        leads_by_stage[str(st)] = int(cnt or 0)

    leads_by_score = {"hot": 0, "warm": 0, "cold": 0}
    for sc, cnt in (await db.execute(lead_by_score_stmt)).all():
        leads_by_score[str(sc)] = int(cnt or 0)

    # 7. Live operational queue snapshot (always current state, not date-filtered)
    status_counts = {"human": 0, "bot": 0, "closed": 0}
    for st, cnt in (
        await db.execute(select(Conversation.status, func.count(Conversation.id)).group_by(Conversation.status))
    ).all():
        status_counts[str(st)] = int(cnt or 0)

    # Determine how many human-assigned conversations are waiting for a staff reply
    human_conv_ids = (
        await db.execute(select(Conversation.id).where(Conversation.status == "human"))
    ).scalars().all()
    human_waiting = 0
    if human_conv_ids:
        latest_pub_msg_subq = (
            select(
                Message.conversation_id,
                func.max(Message.id).label("max_id"),
            )
            .where(
                Message.conversation_id.in_(human_conv_ids),
                Message.is_private.is_(False),
            )
            .group_by(Message.conversation_id)
            .subquery()
        )
        latest_senders = {
            row[0]: row[1]
            for row in (
                await db.execute(
                    select(Message.conversation_id, Message.sender).join(
                        latest_pub_msg_subq, Message.id == latest_pub_msg_subq.c.max_id
                    )
                )
            ).all()
        }
        for cid in human_conv_ids:
            if latest_senders.get(cid) != "staff":
                human_waiting += 1

    open_tickets = int(
        (
            await db.execute(
                select(func.count(Ticket.id)).where(Ticket.status.in_(("open", "in_progress")))
            )
        ).scalar_one()
        or 0
    )
    hot_leads_total = int(
        (await db.execute(select(func.count(Lead.id)).where(Lead.score == "hot"))).scalar_one()
        or 0
    )
    upcoming_demos = int(
        (
            await db.execute(
                select(func.count(Booking.id))
                .join(DemoSlot, DemoSlot.id == Booking.slot_id)
                .where(Booking.status == "confirmed", DemoSlot.starts_at > now_utc)
            )
        ).scalar_one()
        or 0
    )

    # 8. Daily time series in PKT (default 14 days when viewing all-time, capped at 90)
    chart_days = min(period_days or 14, 90)
    today_pkt = now_utc.astimezone(pkt_tz).date()
    start_day_pkt = today_pkt - timedelta(days=chart_days - 1)
    series_cutoff_utc = datetime(
        start_day_pkt.year, start_day_pkt.month, start_day_pkt.day, 0, 0, 0, tzinfo=pkt_tz
    ).astimezone(timezone.utc)

    buckets: dict[str, dict[str, Any]] = {}
    for offset in range(chart_days):
        d = start_day_pkt + timedelta(days=offset)
        key = d.strftime("%Y-%m-%d")
        buckets[key] = {
            "date": key,
            "label": d.strftime("%b %d"),
            "conversations": 0,
            "handoffs": 0,
            "leads": 0,
            "messages": 0,
            "bookings": 0,
        }

    ts_convs = (
        await db.execute(
            select(Conversation.created_at, Conversation.status, Conversation.handoff_reason).where(
                Conversation.created_at >= series_cutoff_utc
            )
        )
    ).all()
    for created_at, st, reason in ts_convs:
        k = _pkt_day_key(created_at, pkt_tz)
        if k in buckets:
            buckets[k]["conversations"] += 1
            if st == "human" or reason is not None:
                buckets[k]["handoffs"] += 1

    ts_leads = (
        await db.execute(select(Lead.created_at).where(Lead.created_at >= series_cutoff_utc))
    ).scalars().all()
    for created_at in ts_leads:
        k = _pkt_day_key(created_at, pkt_tz)
        if k in buckets:
            buckets[k]["leads"] += 1

    ts_msgs = (
        await db.execute(
            select(Message.created_at).where(
                Message.created_at >= series_cutoff_utc,
                Message.is_private.is_(False),
            )
        )
    ).scalars().all()
    for created_at in ts_msgs:
        k = _pkt_day_key(created_at, pkt_tz)
        if k in buckets:
            buckets[k]["messages"] += 1

    # 9. Activity by Time Heatmap (Mon-Sun x 6 PKT time bands)
    heatmap_days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    heatmap_slots = ["9am", "12pm", "3pm", "6pm", "9pm", "Late"]
    heatmap_matrix = [[0 for _ in range(7)] for _ in range(6)]
    hm_stmt = select(Message.created_at).where(Message.is_private.is_(False))
    if cutoff_utc is not None:
        hm_stmt = hm_stmt.where(Message.created_at >= cutoff_utc)
    hm_timestamps = (await db.execute(hm_stmt)).scalars().all()
    for ts in hm_timestamps:
        if ts is None:
            continue
        pkt_dt = ensure_utc(ts).astimezone(pkt_tz)
        dow = pkt_dt.weekday()  # 0=Mon .. 6=Sun
        hr = pkt_dt.hour
        if 8 <= hr < 11:
            slot_idx = 0
        elif 11 <= hr < 14:
            slot_idx = 1
        elif 14 <= hr < 17:
            slot_idx = 2
        elif 17 <= hr < 20:
            slot_idx = 3
        elif 20 <= hr < 23:
            slot_idx = 4
        else:
            slot_idx = 5
        heatmap_matrix[slot_idx][dow] += 1
    heatmap_max = max((max(row) for row in heatmap_matrix), default=0)

    # 10. Recent Team Referrals / Handoffs (for Bento activity feed)
    recent_handoffs_stmt = (
        select(Conversation, Contact.full_name)
        .join(Contact, Conversation.contact_id == Contact.id)
        .where(
            or_(
                Conversation.status == "human",
                Conversation.handoff_reason.is_not(None),
            )
        )
        .order_by(Conversation.last_inbound_at.desc(), Conversation.created_at.desc())
        .limit(8)
    )
    if cutoff_utc is not None:
        recent_handoffs_stmt = recent_handoffs_stmt.where(Conversation.created_at >= cutoff_utc)
    recent_handoff_rows = (await db.execute(recent_handoffs_stmt)).all()
    recent_handoffs = [
        {
            "conversation_id": str(c.id),
            "contact_name": cname or "Student",
            "channel": c.channel,
            "status": c.status,
            "reason": c.handoff_reason or "staff_requested",
            "summary": c.handoff_summary or "",
            "created_at": (c.last_inbound_at or c.created_at).isoformat()
            if (c.last_inbound_at or c.created_at)
            else None,
        }
        for c, cname in recent_handoff_rows
    ]

    ts_bookings = (
        await db.execute(
            select(Booking.created_at).where(
                Booking.created_at >= series_cutoff_utc,
                Booking.status.in_(("confirmed", "attended", "no_show")),
            )
        )
    ).scalars().all()
    for created_at in ts_bookings:
        k = _pkt_day_key(created_at, pkt_tz)
        if k in buckets:
            buckets[k]["bookings"] += 1

    daily_limit = max(1, int(settings.DAILY_LLM_CALL_LIMIT))

    return {
        "period_days": period_days,
        "generated_at": now_utc.isoformat(),
        "queue_snapshot": {
            "human_total": status_counts["human"],
            "human_waiting": human_waiting,
            "bot_active": status_counts["bot"],
            "closed": status_counts["closed"],
            "open_tickets": open_tickets,
            "hot_leads": hot_leads_total,
            "upcoming_demos": upcoming_demos,
        },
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
                    "contact_name": contact_name or "Student",
                    "channel": c.channel,
                    "status": c.status,
                    "reason": c.handoff_reason,
                    "summary": c.handoff_summary,
                    "created_at": c.created_at.isoformat() if c.created_at else None,
                }
                for c, contact_name in unanswered_rows
            ],
            "avg_reply_latency_ms": avg_reply_latency_ms,
            "latency_percentiles": latency_percentiles,
            "handoff_reasons": handoff_reasons,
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
        "channels": channel_map,
        "timeseries": list(buckets.values()),
        "activity_heatmap": {
            "days": heatmap_days,
            "slots": heatmap_slots,
            "matrix": heatmap_matrix,
            "max": heatmap_max,
        },
        "recent_handoffs": recent_handoffs,
        "breakdowns": {
            "leads_by_source": {str(src): int(cnt) for src, cnt in lead_by_source_rows},
            "leads_by_course": {str(name): int(cnt) for name, cnt in lead_by_course_rows},
            "leads_by_stage": leads_by_stage,
            "leads_by_score": leads_by_score,
        },
    }
