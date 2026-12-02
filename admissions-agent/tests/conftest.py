"""Shared pytest fixtures: async SQLite in-memory DB, seeded data, mock LLM, and FastAPI client."""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncGenerator
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

# Ensure zero-cost test environment before importing app modules
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("LLM_PROVIDER", "mock")
os.environ.setdefault("LLM_FALLBACK_CHAIN", "mock")
os.environ.setdefault("WEBHOOK_SECRET", "test-webhook-secret")
os.environ.setdefault("DEBOUNCE_SECONDS", "0")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from app.agent.llm import LLMClient
from app.config import get_settings
from app.db.models import (
    Batch,
    Contact,
    Conversation,
    Course,
    DemoSlot,
    Enrolment,
)
from app.db.session import Base, get_db
from app.gateway.debounce import get_debouncer
from app.gateway.dedup import get_deduplicator
from app.gateway.rate_limit import get_contact_rate_limiter, get_widget_rate_limiter


@pytest.fixture(autouse=True)
def _reset_gateway_singletons():
    """Keep dedup, debounce, and rate-limiter state isolated across tests."""
    get_settings.cache_clear()
    get_debouncer().clear()
    dedup = get_deduplicator()
    if hasattr(dedup, "_memory"):
        dedup._memory.clear()
    for limiter in (get_contact_rate_limiter(), get_widget_rate_limiter()):
        if hasattr(limiter, "_memory"):
            limiter._memory.clear()
    yield
    get_debouncer().clear()
    get_settings.cache_clear()


@pytest_asyncio.fixture
async def db_engine() -> AsyncGenerator[AsyncEngine, None]:
    """Fresh in-memory SQLite async engine with StaticPool per test."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def session_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(
        bind=db_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


@pytest_asyncio.fixture
async def db_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    async with session_factory() as session:
        yield session


@pytest_asyncio.fixture
async def seeded_data(db_session: AsyncSession) -> dict[str, Any]:
    """Seed realistic Pakistani institute courses, batches, demo slots, and contacts."""
    now_utc = datetime.now(timezone.utc)
    today = date.today()

    py_course = Course(
        code="PY-AI-101",
        name="Python & AI Bootcamp",
        category="Programming",
        description="Practical Python, ML, and AI engineering.",
        eligibility="Matric/FSc/BS; no prior coding needed.",
        mode="hybrid",
        fee_amount=Decimal("25000.00"),
        currency="PKR",
        duration_weeks=12,
        active=True,
    )
    web_course = Course(
        code="WEB-FS-102",
        name="Full-Stack Web Development",
        category="Programming",
        description="React, FastAPI, PostgreSQL.",
        eligibility="Basic computer literacy.",
        mode="online",
        fee_amount=Decimal("30000.00"),
        currency="PKR",
        duration_weeks=16,
        active=True,
    )
    inactive_course = Course(
        code="OLD-999",
        name="Legacy Flash Course",
        category="Design",
        mode="onsite",
        fee_amount=Decimal("10000.00"),
        currency="PKR",
        duration_weeks=4,
        active=False,
    )
    db_session.add_all([py_course, web_course, inactive_course])
    await db_session.flush()

    py_batch = Batch(
        course_id=py_course.id,
        name="Python Batch 12",
        starts_on=today + timedelta(days=12),
        schedule="Sat-Sun 19:00-21:00 PKT",
        class_link="https://meet.jit.si/paktech-py-batch-12",
        seats_total=30,
        seats_taken=12,
    )
    db_session.add(py_batch)
    await db_session.flush()

    slot_1 = DemoSlot(
        course_id=py_course.id,
        starts_at=now_utc + timedelta(days=2),
        duration_min=60,
        capacity=5,
        booked=0,
        meet_link="https://meet.jit.si/paktech-demo-1",
    )
    slot_2 = DemoSlot(
        course_id=py_course.id,
        starts_at=now_utc + timedelta(days=4),
        duration_min=60,
        capacity=5,
        booked=0,
        meet_link="https://meet.jit.si/paktech-demo-2",
    )
    db_session.add_all([slot_1, slot_2])
    await db_session.flush()

    web_contact = Contact(
        full_name="Web Visitor",
        phone_e164=None,
        phone_verified_at=None,
        preferred_language="en",
    )
    verified_contact = Contact(
        full_name="Ali Raza",
        phone_e164="+923001112233",
        phone_verified_at=now_utc,
        wa_bsuid="923001112233@c.us",
        preferred_language="roman_urdu",
    )
    db_session.add_all([web_contact, verified_contact])
    await db_session.flush()

    web_conv = Conversation(
        contact_id=web_contact.id,
        channel="web",
        status="bot",
        last_inbound_at=now_utc,
    )
    wa_conv = Conversation(
        contact_id=verified_contact.id,
        channel="whatsapp",
        status="bot",
        last_inbound_at=now_utc,
    )
    db_session.add_all([web_conv, wa_conv])
    await db_session.flush()

    enrolment = Enrolment(
        contact_id=verified_contact.id,
        batch_id=py_batch.id,
        student_code="STU-2026-001",
        fee_due=Decimal("5000.00"),
        status="active",
    )
    db_session.add(enrolment)
    await db_session.commit()

    return {
        "python_course": py_course,
        "web_course": web_course,
        "inactive_course": inactive_course,
        "python_batch": py_batch,
        "slot_1": slot_1,
        "slot_2": slot_2,
        "web_contact": web_contact,
        "verified_contact": verified_contact,
        "web_conversation": web_conv,
        "wa_conversation": wa_conv,
        "enrolment": enrolment,
    }


@pytest.fixture
def mock_llm_client() -> LLMClient:
    return LLMClient(provider="mock", fallback_chain=["mock"])


@pytest_asyncio.fixture
async def async_client(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[httpx.AsyncClient, None]:
    """FastAPI httpx.AsyncClient backed by the isolated in-memory SQLite DB."""
    from app.main import create_app

    app = create_app()

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()
