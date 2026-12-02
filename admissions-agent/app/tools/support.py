"""Enrolled student support tools & strict OTP identity verification (M7).

Security rules:
- A phone number typed in chat is NEVER trusted as verified.
- Web users MUST complete OTP verification before accessing any personal data.
- `get_my_enrolment()` ONLY returns data if `contact.phone_verified_at is not None`.
- Server decides verification state; LLM NEVER supplies or overrides `contact_id`.
- AI NEVER changes fees, grants discounts, or approves refunds (fee_due is strictly read-only).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import (
    Batch,
    Contact,
    Conversation,
    Course,
    Enrolment,
    Ticket,
    VerificationCode,
)
from app.tools.booking import ensure_utc
from app.tools.leads import normalize_phone_e164
from app.tools.registry import ToolContext, ToolResult

logger = logging.getLogger(__name__)


def _hash_otp(code: str) -> str:
    return hashlib.sha256(code.strip().encode("utf-8")).hexdigest()


def _mask_target(target: str) -> str:
    if "@" in target:
        local, _, domain = target.partition("@")
        prefix = local[:2] if len(local) >= 2 else local[:1]
        return f"{prefix}***@{domain}"
    if len(target) > 6:
        return f"{target[:4]}***{target[-3:]}"
    return "***"


async def _deliver_otp(ctx: ToolContext, target: str, code: str) -> bool:
    """Deliver OTP via injected callback or zero-cost WAHA/Gmail SMTP default."""
    if ctx.send_otp_fn is not None:
        return bool(await ctx.send_otp_fn(target, code))

    try:
        from app.channels.waha import default_send_otp

        return bool(await default_send_otp(target, code))
    except ImportError:
        logger.warning("app.channels.waha.default_send_otp unavailable; OTP delivery skipped.")
        return False
    except Exception as exc:
        logger.exception("OTP delivery failed for %s: %s", _mask_target(target), exc)
        return False


async def send_verification_code(
    ctx: ToolContext,
    phone: str,
) -> ToolResult:
    """Generate a 6-digit OTP, store SHA-256 hash + 10-min expiry, rate-limit (3/hr), and deliver."""
    settings = get_settings()
    target = normalize_phone_e164(phone)
    if not target:
        return ToolResult(ok=False, error="Please provide a valid phone number or email address.")

    now_utc = datetime.now(timezone.utc)
    one_hour_ago = now_utc - timedelta(hours=1)

    # Rate limit per contact_id (max OTP_MAX_PER_HOUR, default 3/hour)
    count_stmt = select(func.count(VerificationCode.id)).where(
        VerificationCode.contact_id == ctx.contact_id,
        VerificationCode.created_at >= one_hour_ago,
    )
    count_res = await ctx.db.execute(count_stmt)
    recent_count = int(count_res.scalar() or 0)
    if recent_count >= settings.OTP_MAX_PER_HOUR:
        return ToolResult(
            ok=False,
            error=(
                f"Rate limit exceeded: you can request at most {settings.OTP_MAX_PER_HOUR} "
                "verification codes per hour. Please try again later or ask for staff."
            ),
        )

    code = f"{secrets.randbelow(1_000_000):06d}"
    code_hash = _hash_otp(code)
    expires_at = now_utc + timedelta(minutes=settings.OTP_EXPIRY_MINUTES)

    vc = VerificationCode(
        contact_id=ctx.contact_id,
        phone_e164=target,
        code_hash=code_hash,
        expires_at=expires_at,
        attempts=0,
    )
    ctx.db.add(vc)
    await ctx.db.flush()

    delivered = await _deliver_otp(ctx, target, code)
    if not delivered:
        await ctx.db.commit()
        return ToolResult(
            ok=False,
            error=(
                "We could not deliver the verification code right now. "
                "Please double-check your number/email or ask to speak with staff."
            ),
        )

    await ctx.db.commit()
    return ToolResult(
        ok=True,
        data={
            "sent_to": _mask_target(target),
            "expires_in_minutes": settings.OTP_EXPIRY_MINUTES,
            "message": (
                f"A 6-digit verification code has been sent to {_mask_target(target)}. "
                f"It expires in {settings.OTP_EXPIRY_MINUTES} minutes."
            ),
        },
    )


async def check_verification_code(
    ctx: ToolContext,
    code: str,
) -> ToolResult:
    """Verify the 6-digit OTP on the server; marks contact.phone_verified_at on success."""
    settings = get_settings()
    clean_code = (code or "").strip()
    if not clean_code:
        return ToolResult(ok=False, error="Please enter the 6-digit verification code.")

    now_utc = datetime.now(timezone.utc)

    stmt = (
        select(VerificationCode)
        .where(
            VerificationCode.contact_id == ctx.contact_id,
            VerificationCode.verified_at.is_(None),
        )
        .order_by(VerificationCode.created_at.desc())
        .limit(1)
    )
    res = await ctx.db.execute(stmt)
    vc = res.scalar_one_or_none()
    if vc is None:
        return ToolResult(
            ok=False,
            error="No pending verification code found. Please request a new verification code.",
        )

    if ensure_utc(vc.expires_at) <= now_utc:
        return ToolResult(
            ok=False,
            error="This verification code has expired. Please request a new code.",
        )

    if int(vc.attempts or 0) >= settings.OTP_MAX_ATTEMPTS:
        return ToolResult(
            ok=False,
            error="Maximum verification attempts exceeded. Please request a new code.",
        )

    candidate_hash = _hash_otp(clean_code)
    if not hmac.compare_digest(vc.code_hash, candidate_hash):
        vc.attempts = int(vc.attempts or 0) + 1
        remaining = max(0, settings.OTP_MAX_ATTEMPTS - vc.attempts)
        await ctx.db.commit()
        return ToolResult(
            ok=False,
            error=(
                "Incorrect verification code. "
                + (
                    f"{remaining} attempt(s) remaining."
                    if remaining > 0
                    else "Maximum attempts reached; please request a new code."
                )
            ),
        )

    # Code matches! Server sets verified timestamps.
    vc.verified_at = now_utc

    contact_res = await ctx.db.execute(
        select(Contact).where(Contact.id == ctx.contact_id)
    )
    contact = contact_res.scalar_one_or_none()
    if contact is None:
        return ToolResult(ok=False, error="Contact record not found.")

    contact.phone_verified_at = now_utc
    target = vc.phone_e164
    if "@" in target:
        contact.email = target
    else:
        # Respect partial unique index contacts_verified_phone (phone_e164 WHERE phone_verified_at IS NOT NULL)
        other_res = await ctx.db.execute(
            select(Contact).where(
                Contact.phone_e164 == target,
                Contact.phone_verified_at.is_not(None),
                Contact.id != contact.id,
            )
        )
        other_verified = other_res.scalar_one_or_none()
        if other_verified is None:
            contact.phone_e164 = target

    await ctx.db.commit()
    return ToolResult(
        ok=True,
        data={
            "verified": True,
            "verified_target": _mask_target(target),
            "verified_at": now_utc.isoformat(),
        },
    )


async def _resolve_verified_contact_ids(
    db: AsyncSession,
    contact: Contact,
) -> list[Any]:
    """Return contact IDs whose enrolments this VERIFIED contact is authorized to read.

    Strictly requires `contact.phone_verified_at is not None`.
    Allows safe web<->WhatsApp lookup ONLY on a server-verified phone number.
    """
    contact_ids = [contact.id]

    verified_phones: set[str] = set()
    if contact.phone_e164:
        verified_phones.add(contact.phone_e164)

    vc_res = await db.execute(
        select(VerificationCode.phone_e164).where(
            VerificationCode.contact_id == contact.id,
            VerificationCode.verified_at.is_not(None),
        )
    )
    for (verified_target,) in vc_res.all():
        if verified_target and "@" not in verified_target:
            verified_phones.add(verified_target)

    if verified_phones:
        other_res = await db.execute(
            select(Contact.id).where(
                Contact.phone_e164.in_(list(verified_phones)),
                Contact.id != contact.id,
            )
        )
        for (other_id,) in other_res.all():
            contact_ids.append(other_id)

    return contact_ids


async def get_my_enrolment(ctx: ToolContext) -> ToolResult:
    """Return class timetable, class link, and read-only fee_due for VERIFIED contacts ONLY."""
    contact_res = await ctx.db.execute(
        select(Contact).where(Contact.id == ctx.contact_id)
    )
    contact = contact_res.scalar_one_or_none()

    # STRICT SECURITY GATE: Never trust unverified contact or chat-typed phone numbers
    if contact is None or contact.phone_verified_at is None:
        return ToolResult(
            ok=False,
            data={"verified": False, "verification_required": True},
            error=(
                "Identity verification is required before viewing personal enrolment, "
                "class links, or fee details. Please verify your phone number with a "
                "one-time verification code first."
            ),
        )

    authorized_ids = await _resolve_verified_contact_ids(ctx.db, contact)

    stmt = (
        select(Enrolment, Batch, Course)
        .join(Batch, Batch.id == Enrolment.batch_id)
        .join(Course, Course.id == Batch.course_id)
        .where(Enrolment.contact_id.in_(authorized_ids))
        .order_by(Enrolment.created_at.desc())
    )
    res = await ctx.db.execute(stmt)
    rows = res.all()

    enrolments: list[dict[str, Any]] = []
    for enrolment, batch, course in rows:
        enrolments.append(
            {
                "enrolment_id": str(enrolment.id),
                "student_code": enrolment.student_code,
                "status": enrolment.status,
                "course_id": str(course.id),
                "course_code": course.code,
                "course_name": course.name,
                "batch_id": str(batch.id),
                "batch_name": batch.name,
                "starts_on": batch.starts_on.isoformat(),
                "timetable": batch.schedule,
                "schedule": batch.schedule,
                "class_link": batch.class_link,
                "fee_due": float(enrolment.fee_due),
                "currency": course.currency,
                "fee_due_read_only": True,
            }
        )

    return ToolResult(
        ok=True,
        data={
            "verified": True,
            "count": len(enrolments),
            "enrolments": enrolments,
        },
    )


async def _ensure_conversation_id(ctx: ToolContext) -> Any:
    if ctx.conversation_id is not None:
        return ctx.conversation_id

    stmt = (
        select(Conversation.id)
        .where(Conversation.contact_id == ctx.contact_id)
        .order_by(Conversation.created_at.desc())
        .limit(1)
    )
    res = await ctx.db.execute(stmt)
    existing_id = res.scalar_one_or_none()
    if existing_id is not None:
        return existing_id

    conv = Conversation(
        contact_id=ctx.contact_id,
        channel=ctx.channel if ctx.channel in ("whatsapp", "web") else "web",
        status="bot",
    )
    ctx.db.add(conv)
    await ctx.db.flush()
    return conv.id


async def create_ticket(
    ctx: ToolContext,
    category: str,
    summary: str,
) -> ToolResult:
    """Create a support ticket for complaints, refund inquiries, or certificate requests."""
    clean_category = (category or "").strip().lower()
    clean_summary = (summary or "").strip()
    if not clean_category or not clean_summary:
        return ToolResult(ok=False, error="Both category and summary are required.")

    conv_id = await _ensure_conversation_id(ctx)
    ticket = Ticket(
        conversation_id=conv_id,
        category=clean_category,
        summary=clean_summary,
        status="open",
    )
    ctx.db.add(ticket)
    await ctx.db.commit()

    if ctx.notify_staff_fn is not None:
        try:
            await ctx.notify_staff_fn(
                "ticket",
                {
                    "ticket_id": str(ticket.id),
                    "conversation_id": str(conv_id),
                    "contact_id": str(ctx.contact_id),
                    "category": clean_category,
                    "summary": clean_summary,
                },
            )
        except Exception as exc:
            logger.warning("Failed to dispatch ticket staff notification: %s", exc)

    return ToolResult(
        ok=True,
        data={
            "ticket_id": str(ticket.id),
            "conversation_id": str(conv_id),
            "category": ticket.category,
            "summary": ticket.summary,
            "status": ticket.status,
        },
    )
