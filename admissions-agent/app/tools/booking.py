"""Demo class slot listing, atomic idempotent booking, reschedule, and cancel (M6).

Concurrency guarantees:
- On PostgreSQL: uses atomic conditional UPDATE (`booked < capacity AND starts_at > now`)
  leveraging PostgreSQL row-level locking so 50 concurrent requests for a 5-seat slot
  produce EXACTLY 5 confirmed bookings.
- On SQLite (unit/integration tests): guards the atomic conditional UPDATE + INSERT
  critical section with a per-engine asyncio.Lock to prevent shared-connection
  interleaving on in-memory StaticPool while running the exact same atomic SQL predicate.
- Idempotent retry: repeated calls for the same (slot_id, contact_id, lower(attendee_name))
  return the existing confirmed booking without consuming an extra seat.
- Ownership: `change_booking` strictly verifies `booking.contact_id == ctx.contact_id`.
- Reschedule: takes the new seat and releases the old seat in ONE atomic transaction.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, AsyncIterator, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Booking, Contact, Course, DemoSlot
from app.tools.catalogue import resolve_course
from app.tools.leads import recalculate_lead_score, upsert_lead_record
from app.tools.registry import ToolContext, ToolResult

logger = logging.getLogger(__name__)

# Per-(event_loop, bind) locks used ONLY for SQLite dialects (Postgres uses native row locks)
_SQLITE_LOCKS: dict[tuple[int, int], asyncio.Lock] = {}


def get_pkt_tz() -> timezone | ZoneInfo:
    """Return Asia/Karachi timezone with safe UTC+5 fallback on Windows without tzdata."""
    tz_name = get_settings().INSTITUTE_TIMEZONE or "Asia/Karachi"
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return timezone(timedelta(hours=5), name="PKT")


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_pkt(dt: datetime) -> str:
    """Format a UTC datetime in Pakistan Standard Time (Asia/Karachi, UTC+5)."""
    pkt_dt = ensure_utc(dt).astimezone(get_pkt_tz())
    return pkt_dt.strftime("%Y-%m-%d %I:%M %p PKT")


def generate_jitsi_link(slot_id: uuid.UUID) -> str:
    base = (get_settings().JITSI_BASE_URL or "https://meet.jit.si").rstrip("/")
    return f"{base}/admissions-demo-{str(slot_id).replace('-', '')[:12]}"


def _is_sqlite_session(db: AsyncSession) -> bool:
    bind = db.get_bind()
    if bind is None:
        return False
    return bind.dialect.name == "sqlite"


def _get_sqlite_lock(db: AsyncSession) -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    bind = db.get_bind()
    bind_key = id(bind.engine) if hasattr(bind, "engine") else id(bind)
    key = (loop_id, bind_key)
    lock = _SQLITE_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _SQLITE_LOCKS[key] = lock
    return lock


@asynccontextmanager
async def _dialect_booking_guard(db: AsyncSession) -> AsyncIterator[None]:
    """Serialize SQLite in-process writes; allow full DB-level concurrency on Postgres."""
    if _is_sqlite_session(db):
        lock = _get_sqlite_lock(db)
        async with lock:
            yield
    else:
        yield


def _parse_uuid(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value).strip())
    except ValueError:
        return None


def _parse_from_date_utc(from_date: str | None, now_utc: datetime) -> datetime:
    """Parse an optional YYYY-MM-DD or ISO date string (interpreted in PKT) into UTC."""
    if not from_date or not from_date.strip():
        return now_utc
    raw = from_date.strip()
    pkt = get_pkt_tz()
    try:
        if len(raw) == 10:
            d = date.fromisoformat(raw)
            dt = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=pkt)
            return max(dt.astimezone(timezone.utc), now_utc)
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=pkt)
        return max(parsed.astimezone(timezone.utc), now_utc)
    except ValueError:
        return now_utc


async def list_demo_slots(
    ctx: ToolContext,
    course_id: str,
    from_date: str | None = None,
) -> ToolResult:
    """List future demo slots with available seats, formatted in Pakistan time (PKT)."""
    course = await resolve_course(ctx.db, course_id, active_only=True)
    if course is None:
        return ToolResult(ok=False, error=f"Active course '{course_id}' not found.")

    now_utc = datetime.now(timezone.utc)
    cutoff_utc = _parse_from_date_utc(from_date, now_utc)

    stmt = (
        select(DemoSlot)
        .where(
            DemoSlot.course_id == course.id,
            DemoSlot.starts_at > cutoff_utc,
            DemoSlot.booked < DemoSlot.capacity,
        )
        .order_by(DemoSlot.starts_at.asc())
    )
    res = await ctx.db.execute(stmt)
    slots = list(res.scalars().all())

    slot_items: list[dict[str, Any]] = []
    for s in slots:
        starts_utc = ensure_utc(s.starts_at)
        if starts_utc <= cutoff_utc:
            continue
        slot_items.append(
            {
                "slot_id": str(s.id),
                "course_id": str(course.id),
                "course_code": course.code,
                "course_name": course.name,
                "starts_at_utc": starts_utc.isoformat(),
                "starts_at_pkt": format_pkt(starts_utc),
                "timezone": "Asia/Karachi",
                "duration_min": int(s.duration_min),
                "capacity": int(s.capacity),
                "booked": int(s.booked),
                "seats_remaining": max(0, int(s.capacity) - int(s.booked)),
                "meet_link": s.meet_link,
                "campus_address": s.campus_address,
            }
        )

    return ToolResult(
        ok=True,
        data={
            "course_id": str(course.id),
            "course_name": course.name,
            "timezone": "Asia/Karachi",
            "count": len(slot_items),
            "slots": slot_items,
        },
    )


async def _find_existing_confirmed_booking(
    db: AsyncSession,
    slot_id: uuid.UUID,
    contact_id: uuid.UUID,
    attendee_name: str,
) -> Booking | None:
    stmt = select(Booking).where(
        Booking.slot_id == slot_id,
        Booking.contact_id == contact_id,
        func.lower(Booking.attendee_name) == attendee_name.strip().lower(),
        Booking.status == "confirmed",
    )
    res = await db.execute(stmt)
    return res.scalar_one_or_none()


async def _build_booking_payload(
    db: AsyncSession,
    booking: Booking,
    slot: DemoSlot,
    *,
    idempotent_retry: bool = False,
) -> dict[str, Any]:
    course_res = await db.execute(select(Course).where(Course.id == slot.course_id))
    course = course_res.scalar_one_or_none()
    starts_utc = ensure_utc(slot.starts_at)
    return {
        "booking_id": str(booking.id),
        "slot_id": str(slot.id),
        "course_id": str(slot.course_id),
        "course_name": course.name if course else None,
        "attendee_name": booking.attendee_name,
        "status": booking.status,
        "starts_at_utc": starts_utc.isoformat(),
        "starts_at_pkt": format_pkt(starts_utc),
        "timezone": "Asia/Karachi",
        "duration_min": int(slot.duration_min),
        "meet_link": slot.meet_link,
        "campus_address": slot.campus_address,
        "idempotent_retry": idempotent_retry,
    }


async def book_demo(
    ctx: ToolContext,
    slot_id: str,
    attendee_name: str,
) -> ToolResult:
    """Atomically and idempotently reserve a seat in a demo class slot.

    - Retry by the same (slot_id, contact_id, lower(attendee_name)) returns the
      existing confirmed booking without incrementing booked seats.
    - Enforces `booked < capacity` and `starts_at > now()` atomically in SQL.
    - Auto-generates a free Jitsi Meet link if `meet_link` is empty.
    - Updates the student's lead stage to `demo_booked` and recalculates score.
    """
    parsed_slot_id = _parse_uuid(slot_id)
    if parsed_slot_id is None:
        return ToolResult(ok=False, error=f"Invalid slot_id '{slot_id}'.")

    clean_name = (attendee_name or "").strip()
    if not clean_name:
        return ToolResult(ok=False, error="attendee_name is required.")

    now_utc = datetime.now(timezone.utc)

    async with _dialect_booking_guard(ctx.db):
        # 1. Idempotent retry check
        existing = await _find_existing_confirmed_booking(
            ctx.db, parsed_slot_id, ctx.contact_id, clean_name
        )
        if existing is not None:
            slot_res = await ctx.db.execute(
                select(DemoSlot).where(DemoSlot.id == parsed_slot_id)
            )
            slot = slot_res.scalar_one()
            payload = await _build_booking_payload(
                ctx.db, existing, slot, idempotent_retry=True
            )
            return ToolResult(ok=True, data=payload)

        # 2. Verify slot exists and check future timestamp in Python as well as SQL
        slot_check_res = await ctx.db.execute(
            select(DemoSlot).where(DemoSlot.id == parsed_slot_id)
        )
        slot_check = slot_check_res.scalar_one_or_none()
        if slot_check is None:
            return ToolResult(ok=False, error="Demo slot not found.")
        if ensure_utc(slot_check.starts_at) <= now_utc:
            return ToolResult(
                ok=False, error="This demo slot has already started or passed."
            )

        # 3. Atomic seat reservation
        reserve_stmt = (
            update(DemoSlot)
            .where(
                DemoSlot.id == parsed_slot_id,
                DemoSlot.booked < DemoSlot.capacity,
                DemoSlot.starts_at > now_utc,
            )
            .values(booked=DemoSlot.booked + 1)
        )
        upd_res = await ctx.db.execute(reserve_stmt)
        if (upd_res.rowcount or 0) != 1:
            return ToolResult(
                ok=False,
                error="Sorry, this demo slot is now full. Please choose another available slot.",
            )

        # 4. Insert booking (guard against same-person concurrent retry race)
        booking = Booking(
            slot_id=parsed_slot_id,
            contact_id=ctx.contact_id,
            attendee_name=clean_name,
            status="confirmed",
        )
        ctx.db.add(booking)
        try:
            await ctx.db.flush()
        except IntegrityError:
            await ctx.db.rollback()
            raced = await _find_existing_confirmed_booking(
                ctx.db, parsed_slot_id, ctx.contact_id, clean_name
            )
            if raced is not None:
                slot_res = await ctx.db.execute(
                    select(DemoSlot).where(DemoSlot.id == parsed_slot_id)
                )
                slot = slot_res.scalar_one()
                payload = await _build_booking_payload(
                    ctx.db, raced, slot, idempotent_retry=True
                )
                return ToolResult(ok=True, data=payload)
            return ToolResult(ok=False, error="Could not complete booking due to a concurrent conflict.")

        # 5. Refresh slot & auto-generate free Jitsi Meet link if empty
        slot_res = await ctx.db.execute(
            select(DemoSlot)
            .where(DemoSlot.id == parsed_slot_id)
            .execution_options(populate_existing=True)
        )
        slot = slot_res.scalar_one()
        if not slot.meet_link:
            slot.meet_link = generate_jitsi_link(slot.id)

        # 6. Update lead stage to demo_booked & recalculate deterministic score
        contact_res = await ctx.db.execute(
            select(Contact).where(Contact.id == ctx.contact_id)
        )
        contact = contact_res.scalar_one_or_none()
        if contact is not None:
            if not contact.full_name:
                contact.full_name = clean_name
            lead, _ = await upsert_lead_record(ctx.db, ctx.contact_id, slot.course_id)
            if lead.stage not in ("attended", "enrolled"):
                lead.stage = "demo_booked"
            lead.updated_at = now_utc
            score = await recalculate_lead_score(ctx.db, lead, contact)
            if score == "hot" and ctx.notify_staff_fn is not None:
                try:
                    await ctx.notify_staff_fn(
                        "hot_lead",
                        {
                            "lead_id": str(lead.id),
                            "contact_id": str(contact.id),
                            "booking_id": str(booking.id),
                            "course_id": str(slot.course_id),
                            "stage": lead.stage,
                            "score": score,
                        },
                    )
                except Exception as exc:
                    logger.warning("Failed to notify staff on hot demo booking: %s", exc)

        await ctx.db.commit()
        payload = await _build_booking_payload(
            ctx.db, booking, slot, idempotent_retry=False
        )
        return ToolResult(ok=True, data=payload)


async def change_booking(
    ctx: ToolContext,
    booking_id: str,
    action: Literal["cancel", "reschedule"],
    new_slot_id: str | None = None,
) -> ToolResult:
    """Cancel or atomically reschedule a confirmed demo booking.

    Security rule: strictly verifies `booking.contact_id == ctx.contact_id`.
    Atomicity rule: reschedule reserves the new seat and releases the old seat
    in ONE transaction; if the new slot is full or invalid, the old booking
    remains completely untouched.
    """
    parsed_booking_id = _parse_uuid(booking_id)
    if parsed_booking_id is None:
        return ToolResult(ok=False, error=f"Invalid booking_id '{booking_id}'.")

    now_utc = datetime.now(timezone.utc)

    async with _dialect_booking_guard(ctx.db):
        # Strictly scope query to server-injected ctx.contact_id
        booking_res = await ctx.db.execute(
            select(Booking).where(
                Booking.id == parsed_booking_id,
                Booking.contact_id == ctx.contact_id,
            )
        )
        booking = booking_res.scalar_one_or_none()
        if booking is None:
            return ToolResult(
                ok=False,
                error="Booking not found or you do not have permission to modify it.",
            )

        if booking.status != "confirmed":
            return ToolResult(
                ok=False,
                error=f"Cannot {action} a booking with status '{booking.status}'.",
            )

        old_slot_id = booking.slot_id

        if action == "cancel":
            cancel_stmt = (
                update(Booking)
                .where(
                    Booking.id == parsed_booking_id,
                    Booking.contact_id == ctx.contact_id,
                    Booking.status == "confirmed",
                )
                .values(status="cancelled")
            )
            res = await ctx.db.execute(cancel_stmt)
            if (res.rowcount or 0) != 1:
                return ToolResult(ok=False, error="Booking could not be cancelled.")

            release_stmt = (
                update(DemoSlot)
                .where(DemoSlot.id == old_slot_id)
                .values(
                    booked=case(
                        (DemoSlot.booked > 0, DemoSlot.booked - 1),
                        else_=0,
                    )
                )
            )
            await ctx.db.execute(release_stmt)
            await ctx.db.commit()

            return ToolResult(
                ok=True,
                data={
                    "booking_id": str(parsed_booking_id),
                    "slot_id": str(old_slot_id),
                    "action": "cancel",
                    "status": "cancelled",
                },
            )

        # action == "reschedule"
        parsed_new_slot_id = _parse_uuid(new_slot_id)
        if parsed_new_slot_id is None:
            return ToolResult(
                ok=False, error="A valid new_slot_id is required to reschedule."
            )
        if parsed_new_slot_id == old_slot_id:
            return ToolResult(
                ok=False, error="The new slot is the same as your current booked slot."
            )

        # Check new slot exists & is in the future
        new_slot_res = await ctx.db.execute(
            select(DemoSlot).where(DemoSlot.id == parsed_new_slot_id)
        )
        new_slot = new_slot_res.scalar_one_or_none()
        if new_slot is None:
            return ToolResult(ok=False, error="New demo slot not found.")
        if ensure_utc(new_slot.starts_at) <= now_utc:
            return ToolResult(
                ok=False, error="The new demo slot has already started or passed."
            )

        # Check duplicate confirmed booking on target slot for same attendee
        dup_existing = await _find_existing_confirmed_booking(
            ctx.db, parsed_new_slot_id, ctx.contact_id, booking.attendee_name
        )
        if dup_existing is not None:
            return ToolResult(
                ok=False,
                error="You already have a confirmed booking for that slot.",
            )

        # 1. Atomically reserve seat in new slot
        reserve_new_stmt = (
            update(DemoSlot)
            .where(
                DemoSlot.id == parsed_new_slot_id,
                DemoSlot.booked < DemoSlot.capacity,
                DemoSlot.starts_at > now_utc,
            )
            .values(booked=DemoSlot.booked + 1)
        )
        reserve_res = await ctx.db.execute(reserve_new_stmt)
        if (reserve_res.rowcount or 0) != 1:
            return ToolResult(
                ok=False,
                error="The requested new demo slot is full. Your existing booking was kept.",
            )

        # 2. Release seat in old slot in the SAME transaction
        release_old_stmt = (
            update(DemoSlot)
            .where(DemoSlot.id == old_slot_id)
            .values(
                booked=case(
                    (DemoSlot.booked > 0, DemoSlot.booked - 1),
                    else_=0,
                )
            )
        )
        await ctx.db.execute(release_old_stmt)

        # 3. Point booking to new slot & reset reminders
        booking.slot_id = parsed_new_slot_id
        booking.reminder_24h_sent_at = None
        booking.reminder_2h_sent_at = None
        booking.noshow_followup_sent_at = None

        await ctx.db.refresh(new_slot)
        if not new_slot.meet_link:
            new_slot.meet_link = generate_jitsi_link(new_slot.id)

        try:
            await ctx.db.commit()
        except IntegrityError:
            await ctx.db.rollback()
            return ToolResult(
                ok=False,
                error="Could not reschedule due to a conflicting booking. Your existing booking was kept.",
            )

        payload = await _build_booking_payload(
            ctx.db, booking, new_slot, idempotent_retry=False
        )
        payload["action"] = "reschedule"
        payload["previous_slot_id"] = str(old_slot_id)
        return ToolResult(ok=True, data=payload)
