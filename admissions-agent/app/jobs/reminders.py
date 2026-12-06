"""Idempotent demo reminders & post-slot no-show follow-ups (M9).

Guarantees:
- Plain async functions (`send_demo_reminders_24h`, `send_demo_reminders_2h`,
  `send_noshow_followups`, `run_all_reminders`) work directly in unit tests
  without a live Redis/Celery broker.
- Hard-coded opt-out check: if `contact.opted_out_at is not None`, NEVER send!
- Enforces quiet hours in Pakistan time (`Asia/Karachi`, default 22:00-08:00 PKT).
- Enforces per-person follow-up cap (`MAX_FOLLOWUPS_PER_CONTACT`).
- Idempotent: marks `reminder_24h_sent_at`, `reminder_2h_sent_at`, and
  `noshow_followup_sent_at` so each reminder is sent AT MOST ONCE.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Booking, Contact, Course, DemoSlot
from app.db.session import AsyncSessionLocal, close_db
from app.jobs.celery_app import celery_app
from app.tools.booking import ensure_utc, format_pkt, get_pkt_tz

logger = logging.getLogger(__name__)

SendReminderFn = Callable[[Contact, str], Awaitable[bool]]


def is_quiet_hours(
    now_utc: datetime | None = None,
    *,
    start_hour: int | None = None,
    end_hour: int | None = None,
) -> bool:
    """Return True if `now_utc` falls within institute quiet hours in Pakistan time (PKT)."""
    settings = get_settings()
    start = settings.QUIET_HOURS_START if start_hour is None else start_hour
    end = settings.QUIET_HOURS_END if end_hour is None else end_hour

    ref_utc = ensure_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    pkt_hour = ref_utc.astimezone(get_pkt_tz()).hour

    if start == end:
        return False
    if start > end:
        # Overnight window, e.g. 22:00 -> 08:00 PKT
        return pkt_hour >= start or pkt_hour < end
    return start <= pkt_hour < end


def can_send_to_contact(
    contact: Contact,
    *,
    now_utc: datetime | None = None,
    max_followups: int | None = None,
    enforce_quiet_hours: bool = True,
) -> tuple[bool, str]:
    """Deterministic pre-send eligibility check.

    1. HARD-CODED OPT-OUT CHECK: opted_out_at is not None -> NEVER send!
    2. Per-contact follow-up cap.
    3. Quiet hours in Pakistan time (Asia/Karachi).
    """
    # 1. Hard-coded opt-out check (highest priority)
    if contact.opted_out_at is not None:
        return False, "opted_out"

    # 2. Per-person follow-up cap
    settings = get_settings()
    cap = settings.MAX_FOLLOWUPS_PER_CONTACT if max_followups is None else max_followups
    if cap > 0 and int(contact.followup_count or 0) >= cap:
        return False, "followup_cap_reached"

    # 3. Quiet hours check (PKT)
    if enforce_quiet_hours and is_quiet_hours(now_utc):
        return False, "quiet_hours"

    return True, "ok"


async def _default_send_reminder(contact: Contact, message: str) -> bool:
    """Default zero-cost delivery via WAHA WhatsApp client."""
    from app.channels.waha import whatsapp_target_for_contact

    target = whatsapp_target_for_contact(contact)
    if not target:
        logger.info("Contact %s has no WhatsApp target; skipping outbound reminder.", contact.id)
        return False

    try:
        from app.channels.waha import send_whatsapp_text

        return bool(await send_whatsapp_text(target, message))
    except ImportError:
        logger.warning("app.channels.waha.send_whatsapp_text unavailable; reminder not sent.")
        return False
    except Exception as exc:
        logger.exception("Failed sending reminder to contact %s: %s", contact.id, exc)
        return False


def _build_reminder_message(
    *,
    kind: str,
    attendee_name: str,
    course_name: str,
    slot: DemoSlot,
    institute_name: str,
) -> str:
    pkt_time = format_pkt(slot.starts_at)
    location_line = (
        f"Join link: {slot.meet_link}"
        if slot.meet_link
        else (f"Campus: {slot.campus_address}" if slot.campus_address else "")
    )
    opt_out_footer = "Reply STOP anytime to opt out of reminders."

    if kind == "24h":
        parts = [
            f"Assalam-o-Alaikum {attendee_name}! Reminder from {institute_name}:",
            f"Your demo class for {course_name} is scheduled for {pkt_time}.",
        ]
        if location_line:
            parts.append(location_line)
        parts.append("Need to reschedule or cancel? Just reply here.")
        parts.append(opt_out_footer)
        return "\n".join(parts)

    if kind == "2h":
        parts = [
            f"Assalam-o-Alaikum {attendee_name}! Your {course_name} demo class starts in about 2 hours ({pkt_time}).",
        ]
        if location_line:
            parts.append(location_line)
        parts.append(opt_out_footer)
        return "\n".join(parts)

    # noshow follow-up
    return (
        f"Assalam-o-Alaikum {attendee_name}! We missed you at the {course_name} demo class "
        f"on {pkt_time}. Would you like to reschedule for another free demo slot at {institute_name}?\n"
        f"{opt_out_footer}"
    )


async def send_demo_reminders_24h(
    db: AsyncSession,
    *,
    send_fn: SendReminderFn | None = None,
    now_utc: datetime | None = None,
    enforce_quiet_hours: bool = True,
) -> dict[str, Any]:
    """Send 24-hour pre-demo reminders idempotently."""
    ref_now = ensure_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    sender = send_fn or _default_send_reminder
    institute_name = get_settings().INSTITUTE_NAME

    window_start = ref_now + timedelta(hours=20)
    window_end = ref_now + timedelta(hours=26)

    stmt = (
        select(Booking, DemoSlot, Course, Contact)
        .join(DemoSlot, DemoSlot.id == Booking.slot_id)
        .join(Course, Course.id == DemoSlot.course_id)
        .join(Contact, Contact.id == Booking.contact_id)
        .where(
            Booking.status == "confirmed",
            Booking.reminder_24h_sent_at.is_(None),
            DemoSlot.starts_at >= window_start,
            DemoSlot.starts_at <= window_end,
        )
    )
    res = await db.execute(stmt)
    rows = res.all()

    sent = 0
    skipped: dict[str, int] = {}
    failed = 0

    for booking, slot, course, contact in rows:
        allowed, reason = can_send_to_contact(
            contact,
            now_utc=ref_now,
            enforce_quiet_hours=enforce_quiet_hours,
        )
        if not allowed:
            skipped[reason] = skipped.get(reason, 0) + 1
            continue

        text = _build_reminder_message(
            kind="24h",
            attendee_name=booking.attendee_name,
            course_name=course.name,
            slot=slot,
            institute_name=institute_name,
        )
        try:
            ok = bool(await sender(contact, text))
        except Exception as exc:
            logger.exception("24h reminder delivery failed for booking %s: %s", booking.id, exc)
            ok = False

        if ok:
            booking.reminder_24h_sent_at = ref_now
            contact.followup_count = int(contact.followup_count or 0) + 1
            sent += 1
        else:
            failed += 1

    if sent > 0:
        await db.commit()

    return {"type": "24h", "checked": len(rows), "sent": sent, "skipped": skipped, "failed": failed}


async def send_demo_reminders_2h(
    db: AsyncSession,
    *,
    send_fn: SendReminderFn | None = None,
    now_utc: datetime | None = None,
    enforce_quiet_hours: bool = True,
) -> dict[str, Any]:
    """Send 2-hour pre-demo reminders idempotently."""
    ref_now = ensure_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    sender = send_fn or _default_send_reminder
    institute_name = get_settings().INSTITUTE_NAME

    window_start = ref_now
    window_end = ref_now + timedelta(hours=2, minutes=30)

    stmt = (
        select(Booking, DemoSlot, Course, Contact)
        .join(DemoSlot, DemoSlot.id == Booking.slot_id)
        .join(Course, Course.id == DemoSlot.course_id)
        .join(Contact, Contact.id == Booking.contact_id)
        .where(
            Booking.status == "confirmed",
            Booking.reminder_2h_sent_at.is_(None),
            DemoSlot.starts_at > window_start,
            DemoSlot.starts_at <= window_end,
        )
    )
    res = await db.execute(stmt)
    rows = res.all()

    sent = 0
    skipped: dict[str, int] = {}
    failed = 0

    for booking, slot, course, contact in rows:
        allowed, reason = can_send_to_contact(
            contact,
            now_utc=ref_now,
            enforce_quiet_hours=enforce_quiet_hours,
        )
        if not allowed:
            skipped[reason] = skipped.get(reason, 0) + 1
            continue

        text = _build_reminder_message(
            kind="2h",
            attendee_name=booking.attendee_name,
            course_name=course.name,
            slot=slot,
            institute_name=institute_name,
        )
        try:
            ok = bool(await sender(contact, text))
        except Exception as exc:
            logger.exception("2h reminder delivery failed for booking %s: %s", booking.id, exc)
            ok = False

        if ok:
            booking.reminder_2h_sent_at = ref_now
            contact.followup_count = int(contact.followup_count or 0) + 1
            sent += 1
        else:
            failed += 1

    if sent > 0:
        await db.commit()

    return {"type": "2h", "checked": len(rows), "sent": sent, "skipped": skipped, "failed": failed}


async def send_noshow_followups(
    db: AsyncSession,
    *,
    send_fn: SendReminderFn | None = None,
    now_utc: datetime | None = None,
    enforce_quiet_hours: bool = True,
) -> dict[str, Any]:
    """Send post-slot no-show follow-up messages idempotently."""
    ref_now = ensure_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    sender = send_fn or _default_send_reminder
    institute_name = get_settings().INSTITUTE_NAME

    lookback_limit = ref_now - timedelta(hours=48)

    stmt = (
        select(Booking, DemoSlot, Course, Contact)
        .join(DemoSlot, DemoSlot.id == Booking.slot_id)
        .join(Course, Course.id == DemoSlot.course_id)
        .join(Contact, Contact.id == Booking.contact_id)
        .where(
            Booking.status.in_(("confirmed", "no_show")),
            Booking.noshow_followup_sent_at.is_(None),
            DemoSlot.starts_at >= lookback_limit,
            DemoSlot.starts_at < ref_now,
        )
    )
    res = await db.execute(stmt)
    rows = res.all()

    sent = 0
    skipped: dict[str, int] = {}
    failed = 0
    eligible_count = 0

    for booking, slot, course, contact in rows:
        slot_end = ensure_utc(slot.starts_at) + timedelta(minutes=int(slot.duration_min or 60))
        # Wait at least 30 minutes after the demo slot has ended
        if ref_now < slot_end + timedelta(minutes=30):
            continue

        eligible_count += 1
        allowed, reason = can_send_to_contact(
            contact,
            now_utc=ref_now,
            enforce_quiet_hours=enforce_quiet_hours,
        )
        if not allowed:
            skipped[reason] = skipped.get(reason, 0) + 1
            continue

        text = _build_reminder_message(
            kind="noshow",
            attendee_name=booking.attendee_name,
            course_name=course.name,
            slot=slot,
            institute_name=institute_name,
        )
        try:
            ok = bool(await sender(contact, text))
        except Exception as exc:
            logger.exception("No-show follow-up failed for booking %s: %s", booking.id, exc)
            ok = False

        if ok:
            if booking.status == "confirmed":
                booking.status = "no_show"
            booking.noshow_followup_sent_at = ref_now
            contact.followup_count = int(contact.followup_count or 0) + 1
            sent += 1
        else:
            failed += 1

    if sent > 0:
        await db.commit()

    return {
        "type": "noshow",
        "checked": eligible_count,
        "sent": sent,
        "skipped": skipped,
        "failed": failed,
    }


async def run_all_reminders(
    db: AsyncSession,
    *,
    send_fn: SendReminderFn | None = None,
    now_utc: datetime | None = None,
    enforce_quiet_hours: bool = True,
) -> dict[str, Any]:
    """Run all three reminder jobs sequentially (useful for manual triggers and tests)."""
    r24 = await send_demo_reminders_24h(
        db, send_fn=send_fn, now_utc=now_utc, enforce_quiet_hours=enforce_quiet_hours
    )
    r2 = await send_demo_reminders_2h(
        db, send_fn=send_fn, now_utc=now_utc, enforce_quiet_hours=enforce_quiet_hours
    )
    rns = await send_noshow_followups(
        db, send_fn=send_fn, now_utc=now_utc, enforce_quiet_hours=enforce_quiet_hours
    )
    return {"reminder_24h": r24, "reminder_2h": r2, "noshow_followup": rns}


# ---------------------------------------------------------------------------
# Celery Task Wrappers
# ---------------------------------------------------------------------------


def _run_async(coro: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    return asyncio.run(coro)


async def _exec_with_session(
    fn: Callable[..., Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    # Each Celery task runs in a fresh event loop (asyncio.run). Pooled asyncpg
    # connections are bound to the loop that created them, so dispose the engine
    # before the loop closes; the next task then builds a new one on its own loop.
    try:
        async with AsyncSessionLocal() as db:
            return await fn(db)
    finally:
        await close_db()


@celery_app.task(name="app.jobs.reminders.task_send_demo_reminders_24h")
def task_send_demo_reminders_24h() -> dict[str, Any]:
    return _run_async(_exec_with_session(send_demo_reminders_24h))


@celery_app.task(name="app.jobs.reminders.task_send_demo_reminders_2h")
def task_send_demo_reminders_2h() -> dict[str, Any]:
    return _run_async(_exec_with_session(send_demo_reminders_2h))


@celery_app.task(name="app.jobs.reminders.task_send_noshow_followups")
def task_send_noshow_followups() -> dict[str, Any]:
    return _run_async(_exec_with_session(send_noshow_followups))
