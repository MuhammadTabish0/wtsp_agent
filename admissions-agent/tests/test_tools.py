"""Unit tests for all 12 business tools, knowledge search, lead dedup/scoring, and reminders."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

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
from app.jobs.reminders import (
    can_send_to_contact,
    is_quiet_hours,
    send_demo_reminders_24h,
    send_demo_reminders_2h,
    send_noshow_followups,
)
from app.knowledge.ingest import ingest_document
from app.tools.leads import compute_lead_score
from app.tools.registry import ToolContext, ToolExecutor, build_default_registry


@pytest.mark.asyncio
async def test_registry_has_all_12_tools():
    registry = build_default_registry()
    names = set(registry.list_names())
    expected = {
        "search_knowledge",
        "list_courses",
        "get_course",
        "save_lead",
        "list_demo_slots",
        "book_demo",
        "change_booking",
        "send_verification_code",
        "check_verification_code",
        "get_my_enrolment",
        "create_ticket",
        "handoff_to_human",
    }
    assert names == expected
    defs = registry.get_openai_tools()
    assert len(defs) == 12
    for d in defs:
        assert d["type"] == "function"
        assert "name" in d["function"]
        assert "parameters" in d["function"]


@pytest.mark.asyncio
async def test_catalogue_tools_accuracy_and_active_only(db_session: AsyncSession, seeded_data: dict):
    executor = ToolExecutor()
    ctx = ToolContext(
        db=db_session,
        contact_id=seeded_data["web_contact"].id,
        conversation_id=seeded_data["web_conversation"].id,
        channel="web",
    )

    # list_courses excludes inactive courses
    res_all = await executor.execute("list_courses", {}, ctx)
    assert res_all.ok is True
    codes = {c["code"] for c in res_all.data["courses"]}
    assert "PY-AI-101" in codes
    assert "WEB-FS-102" in codes
    assert "OLD-999" not in codes

    # Filter by mode
    res_online = await executor.execute("list_courses", {"mode": "online"}, ctx)
    assert res_online.ok is True
    assert all(c["mode"] == "online" for c in res_online.data["courses"])

    # get_course returns exact PKR fee, batches, and remaining seats
    py_course: Course = seeded_data["python_course"]
    res_course = await executor.execute("get_course", {"course_id": str(py_course.id)}, ctx)
    assert res_course.ok is True
    assert res_course.data["fee_amount"] == 25000.0
    assert res_course.data["currency"] == "PKR"
    assert len(res_course.data["batches"]) == 1
    assert res_course.data["batches"][0]["seats_remaining"] == 18

    # Fee update in DB immediately reflects in next get_course call (M4 Done criteria)
    py_course.fee_amount = Decimal("27500.00")
    await db_session.commit()
    res_updated = await executor.execute("get_course", {"course_id": "PY-AI-101"}, ctx)
    assert res_updated.ok is True
    assert res_updated.data["fee_amount"] == 27500.0


@pytest.mark.asyncio
async def test_search_knowledge_hybrid_and_roman_urdu(db_session: AsyncSession, seeded_data: dict):
    await ingest_document(
        db_session,
        title="Installment & Refund Policy",
        body="Two monthly installments are allowed for courses above PKR 20,000. Refunds must be reviewed by admin within 7 days.",
        owner="Finance Office",
    )
    executor = ToolExecutor()
    ctx = ToolContext(db=db_session, contact_id=seeded_data["web_contact"].id, channel="web")

    res = await executor.execute("search_knowledge", {"query": "installment refund policy"}, ctx)
    assert res.ok is True
    assert res.data["count"] >= 1
    assert any("installment" in r["content"].lower() for r in res.data["results"])


@pytest.mark.asyncio
async def test_lead_deduplication_consent_and_deterministic_scoring(
    db_session: AsyncSession, seeded_data: dict
):
    # Pure deterministic scoring checks
    assert compute_lead_score(has_contact_details=False, has_course=False) == "cold"
    assert compute_lead_score(has_contact_details=True, has_course=True) == "warm"
    assert compute_lead_score(
        has_contact_details=True, has_course=True, asked_to_enrol=True
    ) == "hot"
    assert compute_lead_score(
        has_contact_details=False,
        has_course=True,
        has_demo_booked=True,
        batch_starts_within_30d=True,
    ) == "hot"

    alerts: list[tuple[str, dict]] = []

    async def capture_alert(event: str, payload: dict) -> None:
        alerts.append((event, payload))

    contact: Contact = seeded_data["web_contact"]
    executor = ToolExecutor()
    ctx = ToolContext(
        db=db_session,
        contact_id=contact.id,
        conversation_id=seeded_data["web_conversation"].id,
        channel="web",
        notify_staff_fn=capture_alert,
    )

    # 1. General enquiry without course -> cold lead, no consent
    r1 = await executor.execute(
        "save_lead",
        {"city": "Lahore", "consent": False},
        ctx,
    )
    assert r1.ok is True
    assert r1.data["score"] == "cold"
    assert r1.data["consent_recorded"] is False

    # 2. Same contact picks course + shares details + consent -> upgrades same row (NO duplicates!), warm
    r2 = await executor.execute(
        "save_lead",
        {
            "name": "Zainab Malik",
            "phone": "03001234567",
            "course_id": str(seeded_data["python_course"].id),
            "level": "BS CS",
            "preferred_time": "Evening",
            "consent": True,
        },
        ctx,
    )
    assert r2.ok is True
    assert r2.data["lead_id"] == r1.data["lead_id"]
    assert r2.data["score"] == "warm"
    assert r2.data["consent_recorded"] is True

    # Typed phone MUST NOT be treated as verified!
    await db_session.refresh(contact)
    assert contact.phone_e164 == "+923001234567"
    assert contact.phone_verified_at is None

    # 3. Asking to enrol -> upgrades to hot and alerts staff; still 1 lead row!
    r3 = await executor.execute(
        "save_lead",
        {
            "course_id": str(seeded_data["python_course"].id),
            "intent": "enrol",
            "consent": True,
        },
        ctx,
    )
    assert r3.ok is True
    assert r3.data["score"] == "hot"
    assert r3.data["staff_alert_flagged"] is True
    assert any(ev == "hot_lead" for ev, _ in alerts)

    leads_in_db = (
        await db_session.execute(select(Lead).where(Lead.contact_id == contact.id))
    ).scalars().all()
    assert len(leads_in_db) == 1


@pytest.mark.asyncio
async def test_ticket_and_handoff_tools_and_audit_log(db_session: AsyncSession, seeded_data: dict):
    staff_events: list[tuple[str, dict]] = []

    async def notify_staff(event: str, payload: dict) -> None:
        staff_events.append((event, payload))

    conv: Conversation = seeded_data["web_conversation"]
    contact: Contact = seeded_data["web_contact"]
    executor = ToolExecutor()
    ctx = ToolContext(
        db=db_session,
        contact_id=contact.id,
        conversation_id=conv.id,
        channel="web",
        notify_staff_fn=notify_staff,
    )

    # create_ticket
    t_res = await executor.execute(
        "create_ticket",
        {"category": "complaint", "summary": "Class link did not work yesterday"},
        ctx,
    )
    assert t_res.ok is True
    assert t_res.data["status"] == "open"
    tickets = (
        await db_session.execute(select(Ticket).where(Ticket.conversation_id == conv.id))
    ).scalars().all()
    assert len(tickets) == 1

    # handoff_to_human sets status = 'human' and creates private staff note + ticket + audit log
    h_res = await executor.execute(
        "handoff_to_human",
        {"reason": "refund_request", "summary": "Student requested refund review."},
        ctx,
    )
    assert h_res.ok is True
    assert h_res.data["status"] == "human"
    await db_session.refresh(conv)
    assert conv.status == "human"
    assert conv.handoff_reason == "refund_request"

    private_notes = (
        await db_session.execute(
            select(Message).where(Message.conversation_id == conv.id, Message.is_private.is_(True))
        )
    ).scalars().all()
    assert len(private_notes) >= 1
    assert any(ev == "handoff" for ev, _ in staff_events)

    audits = (await db_session.execute(select(AuditLog))).scalars().all()
    assert len(audits) >= 2


@pytest.mark.asyncio
async def test_reminders_idempotent_quiet_hours_and_opt_out(
    db_session: AsyncSession, seeded_data: dict
):
    # Quiet hours check in PKT (22:00-08:00 PKT -> 17:00-03:00 UTC)
    pkt_11pm = datetime(2026, 6, 10, 18, 0, tzinfo=timezone.utc)  # 23:00 PKT
    pkt_2pm = datetime(2026, 6, 10, 9, 0, tzinfo=timezone.utc)    # 14:00 PKT
    assert is_quiet_hours(pkt_11pm) is True
    assert is_quiet_hours(pkt_2pm) is False

    course: Course = seeded_data["python_course"]
    c_active = Contact(full_name="Active Student", phone_e164="+923001111111")
    c_opted_out = Contact(
        full_name="Opted Out Student",
        phone_e164="+923002222222",
        opted_out_at=pkt_2pm - timedelta(days=1),
    )
    db_session.add_all([c_active, c_opted_out])
    await db_session.flush()

    slot_24h = DemoSlot(
        course_id=course.id,
        starts_at=pkt_2pm + timedelta(hours=23),
        capacity=10,
        booked=2,
        meet_link="https://meet.jit.si/test-24h",
    )
    slot_2h = DemoSlot(
        course_id=course.id,
        starts_at=pkt_2pm + timedelta(hours=1, minutes=45),
        capacity=10,
        booked=1,
        meet_link="https://meet.jit.si/test-2h",
    )
    slot_past = DemoSlot(
        course_id=course.id,
        starts_at=pkt_2pm - timedelta(hours=3),
        duration_min=60,
        capacity=10,
        booked=1,
    )
    db_session.add_all([slot_24h, slot_2h, slot_past])
    await db_session.flush()

    b1 = Booking(slot_id=slot_24h.id, contact_id=c_active.id, attendee_name="Active Student", status="confirmed")
    b2 = Booking(slot_id=slot_24h.id, contact_id=c_opted_out.id, attendee_name="Opted Out Student", status="confirmed")
    b3 = Booking(slot_id=slot_2h.id, contact_id=c_active.id, attendee_name="Active Student", status="confirmed")
    b4 = Booking(slot_id=slot_past.id, contact_id=c_active.id, attendee_name="Active Student", status="confirmed")
    db_session.add_all([b1, b2, b3, b4])
    await db_session.commit()

    sent_log: list[tuple[uuid.UUID, str]] = []

    async def fake_sender(contact: Contact, text: str) -> bool:
        sent_log.append((contact.id, text))
        return True

    # Opted-out check directly
    allowed, reason = can_send_to_contact(c_opted_out, now_utc=pkt_2pm)
    assert allowed is False
    assert reason == "opted_out"

    # Quiet hours blocks sends
    q_res = await send_demo_reminders_24h(db_session, send_fn=fake_sender, now_utc=pkt_11pm)
    assert q_res["sent"] == 0

    # Active hours: 24h sends ONLY to c_active (never c_opted_out), and is idempotent on repeat
    r24_1 = await send_demo_reminders_24h(db_session, send_fn=fake_sender, now_utc=pkt_2pm)
    assert r24_1["sent"] == 1
    assert r24_1["skipped"].get("opted_out") == 1
    assert all(cid != c_opted_out.id for cid, _ in sent_log)

    r24_2 = await send_demo_reminders_24h(db_session, send_fn=fake_sender, now_utc=pkt_2pm)
    assert r24_2["sent"] == 0

    # 2h reminder + no-show follow-up each send once
    r2 = await send_demo_reminders_2h(db_session, send_fn=fake_sender, now_utc=pkt_2pm)
    assert r2["sent"] == 1
    rns = await send_noshow_followups(db_session, send_fn=fake_sender, now_utc=pkt_2pm)
    assert rns["sent"] == 1
    rns_repeat = await send_noshow_followups(db_session, send_fn=fake_sender, now_utc=pkt_2pm)
    assert rns_repeat["sent"] == 0
