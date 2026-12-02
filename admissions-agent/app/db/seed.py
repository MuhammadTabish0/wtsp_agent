"""Idempotent seed script with realistic Pakistani institute data (PKR fees, Jitsi links, FAQs).

Run directly with:
    python -m app.db.seed
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import (
    Batch,
    Contact,
    Course,
    DemoSlot,
    Enrolment,
    KBChunk,
    KBDocument,
    utc_now,
)
from app.db.session import AsyncSessionLocal, init_db


CAMPUS_ADDRESS = "Plot 42-B, Main Boulevard, Gulberg III, Lahore, Pakistan"


def _jitsi_url(slug: str) -> str:
    base = settings.JITSI_BASE_URL.rstrip("/")
    return f"{base}/{slug}"


SEED_COURSES = [
    {
        "code": "PY-AI-101",
        "name": "Python & Applied AI Bootcamp",
        "category": "Programming & AI",
        "description": (
            "Hands-on Python programming, data analysis, prompt engineering, and building "
            "practical AI applications with free/open-source models."
        ),
        "eligibility": "Intermediate (FA/FSc/ICS/A-Levels) or basic computer literacy. No prior coding required.",
        "mode": "hybrid",
        "fee_amount": Decimal("35000.00"),
        "currency": "PKR",
        "duration_weeks": 12,
        "batches": [
            {
                "name": "Evening Hybrid Batch",
                "offset_days": 14,
                "schedule": "Mon, Wed, Fri — 7:00 PM to 9:00 PM PKT",
                "seats_total": 25,
                "seats_taken": 14,
                "class_link": _jitsi_url("PakTech-PY-AI-101-Evening"),
            },
            {
                "name": "Weekend Hybrid Batch",
                "offset_days": 28,
                "schedule": "Sat & Sun — 2:00 PM to 5:00 PM PKT",
                "seats_total": 30,
                "seats_taken": 8,
                "class_link": _jitsi_url("PakTech-PY-AI-101-Weekend"),
            },
        ],
        "demo_offsets_days": [3, 6, 10],
    },
    {
        "code": "WEB-FS-201",
        "name": "Full-Stack Web Development (React & FastAPI)",
        "category": "Web Development",
        "description": (
            "Build modern full-stack web apps with HTML/CSS, JavaScript, React, Python FastAPI, "
            "and PostgreSQL with real portfolio projects."
        ),
        "eligibility": "Matric/O-Levels or above with a laptop and reliable internet connection.",
        "mode": "online",
        "fee_amount": Decimal("40000.00"),
        "currency": "PKR",
        "duration_weeks": 16,
        "batches": [
            {
                "name": "Online Evening Cohort",
                "offset_days": 18,
                "schedule": "Tue, Thu, Sat — 8:00 PM to 10:00 PM PKT",
                "seats_total": 30,
                "seats_taken": 19,
                "class_link": _jitsi_url("PakTech-WEB-FS-201-Online"),
            },
        ],
        "demo_offsets_days": [4, 8, 12],
    },
    {
        "code": "GD-UI-105",
        "name": "Graphic Design & UI/UX Mastery",
        "category": "Design",
        "description": (
            "Master Adobe Photoshop, Illustrator, Figma UI/UX prototyping, brand identity, "
            "and freelancing portfolios for Fiverr/Upwork."
        ),
        "eligibility": "Matric/O-Levels or above. Beginners welcome; lab PCs available on campus.",
        "mode": "onsite",
        "fee_amount": Decimal("25000.00"),
        "currency": "PKR",
        "duration_weeks": 10,
        "batches": [
            {
                "name": "Campus Afternoon Batch",
                "offset_days": 12,
                "schedule": "Mon to Thu — 3:00 PM to 5:00 PM PKT",
                "seats_total": 20,
                "seats_taken": 11,
                "class_link": None,
            },
        ],
        "demo_offsets_days": [2, 7],
    },
    {
        "code": "IELTS-PRO-301",
        "name": "IELTS Academic & General Prep",
        "category": "English & Test Prep",
        "description": (
            "Intensive 6-week preparation covering Listening, Reading, Writing, and Speaking "
            "with weekly mock tests and personalized band feedback."
        ),
        "eligibility": "Basic English reading and writing ability. Free level check on Day 1.",
        "mode": "hybrid",
        "fee_amount": Decimal("18000.00"),
        "currency": "PKR",
        "duration_weeks": 6,
        "batches": [
            {
                "name": "Morning Hybrid Batch",
                "offset_days": 7,
                "schedule": "Mon to Fri — 10:00 AM to 12:00 PM PKT",
                "seats_total": 20,
                "seats_taken": 15,
                "class_link": _jitsi_url("PakTech-IELTS-PRO-301-Morning"),
            },
        ],
        "demo_offsets_days": [2, 5, 9],
    },
    {
        "code": "DM-ECOM-110",
        "name": "Digital Marketing & E-Commerce",
        "category": "Business & Marketing",
        "description": (
            "Learn Meta Ads, Google Ads, SEO, Shopify, and Daraz store operations tailored "
            "for Pakistani businesses and global freelance clients."
        ),
        "eligibility": "Open to students, job seekers, and small business owners.",
        "mode": "online",
        "fee_amount": Decimal("22000.00"),
        "currency": "PKR",
        "duration_weeks": 8,
        "batches": [
            {
                "name": "Online Night Batch",
                "offset_days": 20,
                "schedule": "Mon, Wed, Fri — 9:00 PM to 10:30 PM PKT",
                "seats_total": 35,
                "seats_taken": 12,
                "class_link": _jitsi_url("PakTech-DM-ECOM-110-Night"),
            },
        ],
        "demo_offsets_days": [5, 11],
    },
]


SEED_KB_DOCUMENTS = [
    {
        "title": "Admission Steps & Eligibility (English / Roman Urdu)",
        "owner": "Admissions Office",
        "version": 1,
        "body": (
            "Admission Process at PakTech Skills Institute:\n"
            "1. Choose your course and attend a free live demo class (online via Jitsi Meet or on campus).\n"
            "2. Submit your name, phone number, city, and preferred batch timing to our admissions counsellor.\n"
            "3. Confirm your seat by paying the registration / first installment fee via Bank Transfer, "
            "JazzCash, or EasyPaisa.\n"
            "4. Receive your student ID code (e.g., PT-2026-XXXX) and class timetable within 24 hours.\n\n"
            "Roman Urdu: Dakhla lene ka tareeqa bohat asaan hai. Pehle free demo class book karein, "
            "phir course aur batch select kar ke fee bank transfer, JazzCash ya EasyPaisa se jama karwayein. "
            "Admission confirm hone par aap ko student ID aur class ka schedule mil jaye ga. "
            "Note: Do not share CNIC numbers or bank card numbers in chat."
        ),
    },
    {
        "title": "Fee Payment & Installment Policy",
        "owner": "Finance Office",
        "version": 1,
        "body": (
            "Payment Methods: We accept Meezan Bank / HBL online transfer, JazzCash, EasyPaisa, "
            "and cash at our Gulberg III, Lahore campus reception.\n"
            "Installments: Courses priced at PKR 25,000 or above can be paid in 2 equal installments "
            "(50% before batch start, 50% by Week 4). Courses below PKR 25,000 are paid in full "
            "before classes start.\n"
            "Scholarships & Discounts: Any special merit discount or sibling discount is reviewed "
            "only by an admissions counsellor — the AI assistant cannot approve or promise discounts.\n"
            "Roman Urdu: PKR 25,000 ya us se zyada fees wale courses 2 equal installments mein ada kiye "
            "ja sakte hain. Kisi bhi discount ya scholarship ke liye counsellor se baat karna zaroori hai."
        ),
    },
    {
        "title": "Refund & Batch Transfer Policy",
        "owner": "Academic Operations",
        "version": 1,
        "body": (
            "Refund Policy: Students may request a fee refund within 7 calendar days of batch start "
            "if they have attended 2 or fewer classes. Registration/processing charges (PKR 2,000) "
            "are non-refundable. All refund requests must be logged as a support ticket and approved "
            "by the Finance Office within 7–10 working days.\n"
            "Batch Transfer: One free batch transfer is permitted within the first 2 weeks subject to "
            "seat availability.\n"
            "Roman Urdu: Refund ki darkhwast batch shuru hone ke 7 din ke andar di ja sakti hai. "
            "Refund ya payment dispute ke liye support ticket banaya jata hai aur hamara staff handle karta hai."
        ),
    },
    {
        "title": "Campus Address, Timings & Online Class Requirements",
        "owner": "Student Affairs",
        "version": 1,
        "body": (
            f"Campus Location: {CAMPUS_ADDRESS}.\n"
            "Reception & Support Hours: Monday to Saturday, 9:00 AM to 6:00 PM PKT (closed Sunday and public holidays).\n"
            "Online Classes: Held live on Jitsi Meet (free in-browser video meetings — no paid Zoom account needed). "
            "All online and hybrid sessions are recorded and shared with enrolled students.\n"
            "Requirements: A laptop or desktop PC with at least 8 GB RAM is recommended for coding/design courses, "
            "along with a stable 10 Mbps internet connection.\n"
            "Roman Urdu: Hamara campus Gulberg III, Lahore mein waqia hai. Online classes Jitsi Meet par hoti hain "
            "aur recordings bhi milti hain."
        ),
    },
    {
        "title": "Certificates, Attendance & Demo Classes FAQ",
        "owner": "Academic Operations",
        "version": 1,
        "body": (
            "Certificates: Every student who maintains at least 75% attendance and completes the final capstone project "
            "receives a verified PakTech Skills Institute Completion Certificate (digital + printed).\n"
            "Job Guarantee Policy: We provide CV review, LinkedIn/freelancing guidance, and mock interviews, "
            "but we do NOT promise or guarantee jobs or specific freelance income.\n"
            "Demo Classes: Free 60-minute live demo sessions run every week for every course. "
            "You can book, reschedule, or cancel your demo slot anytime through chat.\n"
            "Roman Urdu: Course mukammal karne aur 75% attendance par verified certificate milta hai. "
            "Hum career aur freelancing guidance dete hain lekin job ki guarantee nahi dete."
        ),
    },
]


async def seed_database(session: Optional[AsyncSession] = None) -> dict[str, int]:
    """Seed courses, batches, demo slots, sample enrolled students, and FAQs idempotently."""
    owns_session = session is None
    if owns_session:
        await init_db()
        session = AsyncSessionLocal()

    assert session is not None
    counts = {
        "courses": 0,
        "batches": 0,
        "demo_slots": 0,
        "contacts": 0,
        "enrolments": 0,
        "kb_documents": 0,
    }

    try:
        today = date.today()
        now_utc = utc_now()
        first_py_batch: Optional[Batch] = None
        first_web_batch: Optional[Batch] = None

        # 1. Seed Courses, Batches, and Demo Slots
        for c_data in SEED_COURSES:
            existing_course = (
                await session.execute(select(Course).where(Course.code == c_data["code"]))
            ).scalar_one_or_none()

            if existing_course is None:
                course = Course(
                    code=c_data["code"],
                    name=c_data["name"],
                    category=c_data["category"],
                    description=c_data["description"],
                    eligibility=c_data["eligibility"],
                    mode=c_data["mode"],
                    fee_amount=c_data["fee_amount"],
                    currency=c_data["currency"],
                    duration_weeks=c_data["duration_weeks"],
                    active=True,
                )
                session.add(course)
                await session.flush()
                counts["courses"] += 1
            else:
                course = existing_course

            existing_batches = (
                await session.execute(select(Batch).where(Batch.course_id == course.id))
            ).scalars().all()

            if not existing_batches:
                for b_data in c_data["batches"]:
                    batch = Batch(
                        course_id=course.id,
                        name=b_data["name"],
                        starts_on=today + timedelta(days=b_data["offset_days"]),
                        schedule=b_data["schedule"],
                        class_link=b_data["class_link"],
                        seats_total=b_data["seats_total"],
                        seats_taken=b_data["seats_taken"],
                    )
                    session.add(batch)
                    await session.flush()
                    counts["batches"] += 1
                    existing_batches.append(batch)

            if course.code == "PY-AI-101" and existing_batches:
                first_py_batch = existing_batches[0]
            if course.code == "WEB-FS-201" and existing_batches:
                first_web_batch = existing_batches[0]

            existing_slots = (
                await session.execute(select(DemoSlot).where(DemoSlot.course_id == course.id))
            ).scalars().all()

            if not existing_slots:
                for idx, offset in enumerate(c_data["demo_offsets_days"], start=1):
                    # 14:00 UTC == 7:00 PM PKT (UTC+5)
                    slot_day = (now_utc + timedelta(days=offset)).date()
                    starts_at = datetime(
                        slot_day.year, slot_day.month, slot_day.day, 14, 0, tzinfo=timezone.utc
                    )
                    slot = DemoSlot(
                        course_id=course.id,
                        starts_at=starts_at,
                        duration_min=60,
                        capacity=15,
                        booked=2 if idx == 1 else 0,
                        meet_link=(
                            None
                            if course.mode == "onsite"
                            else _jitsi_url(f"PakTechDemo-{course.code}-S{idx}")
                        ),
                        campus_address=(
                            CAMPUS_ADDRESS if course.mode in ("onsite", "hybrid") else None
                        ),
                    )
                    session.add(slot)
                    counts["demo_slots"] += 1

        # 2. Seed Sample Verified Enrolled Students
        sample_students = [
            {
                "full_name": "Ali Raza",
                "phone_e164": "+923001234567",
                "email": "ali.raza@example.com",
                "wa_bsuid": "923001234567@c.us",
                "preferred_language": "roman_urdu",
                "student_code": "PT-2026-0042",
                "fee_due": Decimal("10000.00"),
                "batch": first_py_batch,
            },
            {
                "full_name": "Fatima Noor",
                "phone_e164": "+923219876543",
                "email": "fatima.noor@example.com",
                "wa_bsuid": "923219876543@c.us",
                "preferred_language": "en",
                "student_code": "PT-2026-0088",
                "fee_due": Decimal("0.00"),
                "batch": first_web_batch,
            },
        ]

        for stu in sample_students:
            if stu["batch"] is None:
                continue
            existing_enrol = (
                await session.execute(
                    select(Enrolment).where(Enrolment.student_code == stu["student_code"])
                )
            ).scalar_one_or_none()
            if existing_enrol is not None:
                continue

            contact = (
                await session.execute(
                    select(Contact).where(Contact.phone_e164 == stu["phone_e164"])
                )
            ).scalar_one_or_none()
            if contact is None:
                contact = Contact(
                    full_name=stu["full_name"],
                    phone_e164=stu["phone_e164"],
                    phone_verified_at=now_utc,
                    email=stu["email"],
                    wa_bsuid=stu["wa_bsuid"],
                    preferred_language=stu["preferred_language"],
                    marketing_opt_in=True,
                )
                session.add(contact)
                await session.flush()
                counts["contacts"] += 1

            enrolment = Enrolment(
                contact_id=contact.id,
                batch_id=stu["batch"].id,
                student_code=stu["student_code"],
                fee_due=stu["fee_due"],
                status="active",
            )
            session.add(enrolment)
            counts["enrolments"] += 1

        # 3. Seed Knowledge Base Documents & Initial Chunks
        review_date = today + timedelta(days=90)
        for doc_data in SEED_KB_DOCUMENTS:
            existing_doc = (
                await session.execute(
                    select(KBDocument).where(KBDocument.title == doc_data["title"])
                )
            ).scalar_one_or_none()
            if existing_doc is not None:
                continue

            doc = KBDocument(
                title=doc_data["title"],
                body=doc_data["body"],
                owner=doc_data["owner"],
                version=doc_data["version"],
                review_on=review_date,
                active=True,
            )
            session.add(doc)
            await session.flush()

            # Create paragraph-level chunks so search works immediately out of the box
            paragraphs = [p.strip() for p in doc_data["body"].split("\n\n") if p.strip()]
            for idx, para in enumerate(paragraphs):
                session.add(
                    KBChunk(
                        document_id=doc.id,
                        chunk_index=idx,
                        content=f"{doc_data['title']}\n{para}",
                        embedding=None,
                    )
                )
            counts["kb_documents"] += 1

        await session.commit()
        return counts
    except Exception:
        await session.rollback()
        raise
    finally:
        if owns_session:
            await session.close()


async def _main() -> None:
    counts = await seed_database()
    print(f"Seed complete: {counts}")


if __name__ == "__main__":
    asyncio.run(_main())
