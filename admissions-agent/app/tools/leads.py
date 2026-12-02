"""Lead capture, deduplicated upsert, consent tracking, and deterministic scoring (M5)."""

from __future__ import annotations

import logging
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Batch, Booking, Contact, DemoSlot, Lead
from app.tools.catalogue import resolve_course
from app.tools.registry import ToolContext, ToolResult

logger = logging.getLogger(__name__)

LeadScore = Literal["hot", "warm", "cold"]

_ENROL_INTENT_KEYWORDS = (
    "enrol",
    "enroll",
    "admission",
    "register",
    "registration",
    "apply",
    "join",
    "sign up",
    "signup",
    "dakhla",
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def normalize_phone_e164(phone: str | None) -> str | None:
    """Normalize a phone string into E.164 format (handling Pakistani +92 numbers)."""
    if not phone:
        return None
    raw = phone.strip()
    if not raw:
        return None
    if "@" in raw:
        return raw.lower()
    cleaned = re.sub(r"[\s\-\(\)]+", "", raw)
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    elif cleaned.startswith("03") and len(cleaned) == 11 and cleaned.isdigit():
        cleaned = "+92" + cleaned[1:]
    elif cleaned.startswith("92") and len(cleaned) == 12 and cleaned.isdigit():
        cleaned = "+" + cleaned
    elif not cleaned.startswith("+") and cleaned.isdigit() and len(cleaned) >= 10:
        cleaned = "+" + cleaned
    return cleaned


def compute_lead_score(
    *,
    has_contact_details: bool,
    has_course: bool,
    asked_to_enrol: bool = False,
    has_demo_booked: bool = False,
    batch_starts_within_30d: bool = False,
) -> LeadScore:
    """Deterministic lead scoring per M5 specification.

    - hot: asked to enrol, OR booked a demo for a batch starting within 30 days.
    - warm: gave contact details AND a course (or booked a demo).
    - cold: general questions only.
    """
    if asked_to_enrol:
        return "hot"
    if has_demo_booked and batch_starts_within_30d:
        return "hot"
    if (has_contact_details and has_course) or has_demo_booked:
        return "warm"
    return "cold"


async def course_has_batch_within_days(
    db: AsyncSession,
    course_id: uuid.UUID | None,
    days: int = 30,
    today: date | None = None,
) -> bool:
    """Return True if the course has a batch starting between today and today + days."""
    if course_id is None:
        return False
    ref_day = today or utcnow().date()
    horizon = ref_day + timedelta(days=days)
    stmt = (
        select(Batch.id)
        .where(
            Batch.course_id == course_id,
            Batch.starts_on >= ref_day,
            Batch.starts_on <= horizon,
        )
        .limit(1)
    )
    res = await db.execute(stmt)
    return res.scalar_one_or_none() is not None


async def contact_has_confirmed_demo(
    db: AsyncSession,
    contact_id: uuid.UUID,
    course_id: uuid.UUID | None,
) -> bool:
    """Return True if contact has a confirmed demo booking for the given course."""
    if course_id is None:
        return False
    stmt = (
        select(Booking.id)
        .join(DemoSlot, DemoSlot.id == Booking.slot_id)
        .where(
            Booking.contact_id == contact_id,
            Booking.status == "confirmed",
            DemoSlot.course_id == course_id,
        )
        .limit(1)
    )
    res = await db.execute(stmt)
    return res.scalar_one_or_none() is not None


def _intent_indicates_enrolment(intent: str | None) -> bool:
    if not intent:
        return False
    lowered = intent.strip().lower()
    return any(kw in lowered for kw in _ENROL_INTENT_KEYWORDS)


async def recalculate_lead_score(
    db: AsyncSession,
    lead: Lead,
    contact: Contact,
    *,
    asked_to_enrol: bool = False,
) -> LeadScore:
    """Recalculate and assign deterministic score on a Lead instance."""
    has_contact_details = bool(
        (contact.full_name and contact.full_name.strip())
        or (contact.phone_e164 and contact.phone_e164.strip())
        or (contact.email and contact.email.strip())
    )
    has_course = lead.course_id is not None
    has_demo_booked = lead.stage in ("demo_booked", "attended", "enrolled") or (
        await contact_has_confirmed_demo(db, contact.id, lead.course_id)
    )
    batch_within_30d = await course_has_batch_within_days(db, lead.course_id, days=30)

    new_score = compute_lead_score(
        has_contact_details=has_contact_details,
        has_course=has_course,
        asked_to_enrol=asked_to_enrol,
        has_demo_booked=has_demo_booked,
        batch_starts_within_30d=batch_within_30d,
    )
    lead.score = new_score
    return new_score


async def upsert_lead_record(
    db: AsyncSession,
    contact_id: uuid.UUID,
    course_id: uuid.UUID | None = None,
) -> tuple[Lead, bool]:
    """Fetch or create a unique Lead row for (contact_id, course_id).

    If a course_id is provided and no lead exists for (contact_id, course_id),
    upgrades an existing (contact_id, NULL) lead if present so a contact never
    accumulates duplicate leads when they later choose a course.
    """
    if course_id is not None:
        stmt = select(Lead).where(
            Lead.contact_id == contact_id,
            Lead.course_id == course_id,
        )
        res = await db.execute(stmt)
        existing = res.scalar_one_or_none()
        if existing is not None:
            return existing, False

        # Upgrade an unassigned (course_id IS NULL) lead if one exists for this contact
        unassigned_stmt = select(Lead).where(
            Lead.contact_id == contact_id,
            Lead.course_id.is_(None),
        )
        unassigned_res = await db.execute(unassigned_stmt)
        unassigned = unassigned_res.scalar_one_or_none()
        if unassigned is not None:
            unassigned.course_id = course_id
            return unassigned, False
    else:
        stmt = select(Lead).where(
            Lead.contact_id == contact_id,
            Lead.course_id.is_(None),
        )
        res = await db.execute(stmt)
        existing = res.scalar_one_or_none()
        if existing is not None:
            return existing, False

    lead = Lead(
        contact_id=contact_id,
        course_id=course_id,
        stage="new",
        score="cold",
    )
    db.add(lead)
    await db.flush()
    return lead, True


async def save_lead(
    ctx: ToolContext,
    name: str | None = None,
    phone: str | None = None,
    course_id: str | None = None,
    level: str | None = None,
    preferred_time: str | None = None,
    city: str | None = None,
    source: str | None = None,
    consent: bool = False,
    intent: str | None = None,
) -> ToolResult:
    """Create or update a student lead for the server-verified ctx.contact_id.

    Security & Privacy rules:
    - Uses ONLY server-injected ctx.contact_id.
    - NEVER sets contact.phone_verified_at (typed phone in chat is NEVER trusted).
    - Records consent_at ONLY when consent=True; never enables unsolicited marketing_opt_in.
    """
    contact_res = await ctx.db.execute(select(Contact).where(Contact.id == ctx.contact_id))
    contact = contact_res.scalar_one_or_none()
    if contact is None:
        return ToolResult(ok=False, error="Contact record not found.")

    resolved_course_id: uuid.UUID | None = None
    resolved_course_name: str | None = None
    if course_id:
        course = await resolve_course(ctx.db, course_id, active_only=True)
        if course is None:
            return ToolResult(
                ok=False,
                error=f"Course '{course_id}' not found. Please check available courses first.",
            )
        resolved_course_id = course.id
        resolved_course_name = course.name

    # Update contact fields safely (NEVER mark phone_verified_at here!)
    if name and name.strip():
        contact.full_name = name.strip()

    normalized_phone = normalize_phone_e164(phone)
    if normalized_phone:
        if "@" in normalized_phone:
            contact.email = normalized_phone
        elif contact.phone_verified_at is None:
            # Store unverified contact phone; phone_verified_at stays None
            contact.phone_e164 = normalized_phone

    lead, created = await upsert_lead_record(
        ctx.db,
        contact_id=contact.id,
        course_id=resolved_course_id,
    )

    if level and level.strip():
        lead.education_level = level.strip()
    if preferred_time and preferred_time.strip():
        lead.preferred_time = preferred_time.strip()
    if city and city.strip():
        lead.city = city.strip()
    if source and source.strip():
        lead.source = source.strip()
    elif not lead.source:
        lead.source = ctx.channel

    now = utcnow()
    if consent is True:
        if lead.consent_at is None:
            lead.consent_at = now
        # Only opt in for follow-up if the user has NOT opted out
        if contact.opted_out_at is None:
            contact.marketing_opt_in = True

    # Stage progression (never downgrade demo_booked / attended / enrolled)
    has_details = bool(contact.full_name or contact.phone_e164 or contact.email)
    if lead.stage == "new" and has_details and lead.course_id is not None:
        lead.stage = "qualified"

    asked_to_enrol = _intent_indicates_enrolment(intent)
    previous_score = lead.score
    score = await recalculate_lead_score(
        ctx.db,
        lead,
        contact,
        asked_to_enrol=asked_to_enrol,
    )
    lead.updated_at = now

    await ctx.db.commit()

    staff_alerted = False
    if score == "hot":
        staff_alerted = True
        if ctx.notify_staff_fn is not None:
            try:
                await ctx.notify_staff_fn(
                    "hot_lead",
                    {
                        "lead_id": str(lead.id),
                        "contact_id": str(contact.id),
                        "conversation_id": str(ctx.conversation_id) if ctx.conversation_id else None,
                        "name": contact.full_name,
                        "phone": contact.phone_e164,
                        "course_id": str(lead.course_id) if lead.course_id else None,
                        "course_name": resolved_course_name,
                        "stage": lead.stage,
                        "score": score,
                        "previous_score": previous_score,
                    },
                )
            except Exception as exc:
                logger.warning("Failed to dispatch hot_lead staff notification: %s", exc)

    return ToolResult(
        ok=True,
        data={
            "lead_id": str(lead.id),
            "created": created,
            "contact_id": str(contact.id),
            "course_id": str(lead.course_id) if lead.course_id else None,
            "course_name": resolved_course_name,
            "name": contact.full_name,
            "phone": contact.phone_e164,
            "education_level": lead.education_level,
            "preferred_time": lead.preferred_time,
            "city": lead.city,
            "source": lead.source,
            "stage": lead.stage,
            "score": lead.score,
            "consent_recorded": lead.consent_at is not None,
            "staff_alert_flagged": staff_alerted,
        },
    )
