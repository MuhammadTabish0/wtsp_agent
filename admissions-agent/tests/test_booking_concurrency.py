"""Concurrency, idempotency, atomic reschedule, and cancel tests for demo bookings (M6)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Booking, Contact, Course, DemoSlot
from app.tools.booking import book_demo, change_booking, list_demo_slots
from app.tools.registry import ToolContext


@pytest.mark.asyncio
async def test_50_concurrent_booking_requests_for_5_seat_slot(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_data: dict,
):
    """M6 Done criteria: 50 simultaneous requests for a 5-seat slot -> EXACTLY 5 confirmed bookings."""
    course: Course = seeded_data["python_course"]

    # Create a dedicated 5-seat future slot and 50 distinct contacts
    async with session_factory() as setup_db:
        slot = DemoSlot(
            course_id=course.id,
            starts_at=datetime.now(timezone.utc) + timedelta(days=3),
            duration_min=60,
            capacity=5,
            booked=0,
            meet_link=None,  # verify auto Jitsi Meet generation too
        )
        setup_db.add(slot)
        contacts = [
            Contact(full_name=f"Applicant {i}", phone_e164=f"+92310{i:07d}")
            for i in range(50)
        ]
        setup_db.add_all(contacts)
        await setup_db.commit()
        slot_id = slot.id
        contact_ids = [(c.id, c.full_name) for c in contacts]

    async def attempt_booking(cid, name: str):
        async with session_factory() as db:
            ctx = ToolContext(db=db, contact_id=cid, channel="web")
            return await book_demo(ctx, slot_id=str(slot_id), attendee_name=name)

    results = await asyncio.gather(*(attempt_booking(cid, name) for cid, name in contact_ids))

    succeeded = [r for r in results if r.ok]
    failed = [r for r in results if not r.ok]

    assert len(succeeded) == 5, f"Expected exactly 5 confirmed bookings, got {len(succeeded)}"
    assert len(failed) == 45

    # Verify auto-generated Jitsi Meet links
    for r in succeeded:
        assert r.data["meet_link"] and "meet.jit.si" in r.data["meet_link"]
        assert "PKT" in r.data["starts_at_pkt"]

    # Verify database invariants: booked == 5 and confirmed rows == 5 (zero overbooking)
    async with session_factory() as verify_db:
        db_slot = await verify_db.get(DemoSlot, slot_id)
        assert db_slot is not None
        assert db_slot.booked == 5
        assert db_slot.booked <= db_slot.capacity

        confirmed_count = (
            await verify_db.execute(
                select(func.count(Booking.id)).where(
                    Booking.slot_id == slot_id,
                    Booking.status == "confirmed",
                )
            )
        ).scalar_one()
        assert confirmed_count == 5


@pytest.mark.asyncio
async def test_idempotent_booking_retry_does_not_double_book(
    db_session: AsyncSession, seeded_data: dict
):
    slot: DemoSlot = seeded_data["slot_1"]
    contact: Contact = seeded_data["web_contact"]
    ctx = ToolContext(db=db_session, contact_id=contact.id, channel="web")

    first = await book_demo(ctx, slot_id=str(slot.id), attendee_name="Usman Ahmed")
    assert first.ok is True
    assert first.data["idempotent_retry"] is False

    # Retry with different casing -> returns exact same booking_id and does NOT consume a 2nd seat
    retry = await book_demo(ctx, slot_id=str(slot.id), attendee_name="usman ahmed")
    assert retry.ok is True
    assert retry.data["idempotent_retry"] is True
    assert retry.data["booking_id"] == first.data["booking_id"]

    await db_session.refresh(slot)
    assert slot.booked == 1


@pytest.mark.asyncio
async def test_atomic_reschedule_and_cancel_and_ownership_enforcement(
    db_session: AsyncSession, seeded_data: dict
):
    slot_1: DemoSlot = seeded_data["slot_1"]
    slot_2: DemoSlot = seeded_data["slot_2"]
    owner: Contact = seeded_data["web_contact"]
    attacker: Contact = seeded_data["verified_contact"]

    owner_ctx = ToolContext(db=db_session, contact_id=owner.id, channel="web")
    attacker_ctx = ToolContext(db=db_session, contact_id=attacker.id, channel="whatsapp")

    # Book slot_1
    booked = await book_demo(owner_ctx, slot_id=str(slot_1.id), attendee_name="Sana Khan")
    assert booked.ok is True
    booking_id = booked.data["booking_id"]

    await db_session.refresh(slot_1)
    assert slot_1.booked == 1
    assert slot_2.booked == 0

    # Security: another contact CANNOT cancel or reschedule owner's booking
    stolen_cancel = await change_booking(attacker_ctx, booking_id=booking_id, action="cancel")
    assert stolen_cancel.ok is False

    # Reschedule to a FULL slot must fail atomically and leave old slot & booking untouched!
    full_slot = DemoSlot(
        course_id=seeded_data["python_course"].id,
        starts_at=datetime.now(timezone.utc) + timedelta(days=5),
        capacity=1,
        booked=1,
    )
    db_session.add(full_slot)
    await db_session.commit()

    failed_resched = await change_booking(
        owner_ctx,
        booking_id=booking_id,
        action="reschedule",
        new_slot_id=str(full_slot.id),
    )
    assert failed_resched.ok is False
    await db_session.refresh(slot_1)
    assert slot_1.booked == 1

    # Valid atomic reschedule: takes slot_2 seat and releases slot_1 seat in ONE transaction
    resched = await change_booking(
        owner_ctx,
        booking_id=booking_id,
        action="reschedule",
        new_slot_id=str(slot_2.id),
    )
    assert resched.ok is True
    await db_session.refresh(slot_1)
    await db_session.refresh(slot_2)
    assert slot_1.booked == 0
    assert slot_2.booked == 1

    # Cancel releases slot_2 seat
    cancelled = await change_booking(owner_ctx, booking_id=booking_id, action="cancel")
    assert cancelled.ok is True
    await db_session.refresh(slot_2)
    assert slot_2.booked == 0

    # list_demo_slots formats times in PKT and excludes past/full slots
    slots_res = await list_demo_slots(owner_ctx, course_id=str(seeded_data["python_course"].id))
    assert slots_res.ok is True
    returned_ids = {s["slot_id"] for s in slots_res.data["slots"]}
    assert str(full_slot.id) not in returned_ids
    assert str(slot_1.id) in returned_ids
    assert all("PKT" in s["starts_at_pkt"] for s in slots_res.data["slots"])
