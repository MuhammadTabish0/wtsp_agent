"""SQLAlchemy 2.0 ORM models for the Admissions Agent.

Compatible with both PostgreSQL 16 (+ pgvector) in production and SQLite (aiosqlite)
for fast local unit & concurrency tests.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base


def utc_now() -> datetime:
    """Return current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC DateTime that remains offset-aware on SQLite and PostgreSQL."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: Optional[datetime], dialect: Any) -> Optional[datetime]:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def process_result_value(self, value: Optional[datetime], dialect: Any) -> Optional[datetime]:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class EmbeddingVector(TypeDecorator):
    """Stores 384-dim embeddings as pgvector Vector(384) on Postgres and JSON list on SQLite."""

    impl = JSON
    cache_ok = True

    def __init__(self, dim: int = 384) -> None:
        super().__init__()
        self.dim = dim

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            try:
                from pgvector.sqlalchemy import Vector

                return dialect.type_descriptor(Vector(self.dim))
            except ImportError:
                pass
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value: Any, dialect: Any) -> Optional[list[float]]:
        if value is None:
            return None
        if hasattr(value, "tolist"):
            return [float(x) for x in value.tolist()]
        return [float(x) for x in value]

    def process_result_value(self, value: Any, dialect: Any) -> Optional[list[float]]:
        if value is None:
            return None
        if hasattr(value, "tolist"):
            return [float(x) for x in value.tolist()]
        if isinstance(value, str):
            return [float(x) for x in json.loads(value)]
        return [float(x) for x in value]


BIGINT_ID = BigInteger().with_variant(Integer, "sqlite")
JSON_DATA = JSON().with_variant(JSONB, "postgresql")


class Contact(Base):
    """Student or prospective applicant across WhatsApp and Website channels."""

    __tablename__ = "contacts"
    __table_args__ = (
        Index(
            "contacts_verified_phone",
            "phone_e164",
            unique=True,
            sqlite_where=text("phone_verified_at IS NOT NULL"),
            postgresql_where=text("phone_verified_at IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    full_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    phone_e164: Mapped[Optional[str]] = mapped_column(Text, nullable=True, index=True)
    phone_verified_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    email: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    wa_bsuid: Mapped[Optional[str]] = mapped_column(Text, unique=True, nullable=True)
    preferred_language: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    marketing_opt_in: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    opted_out_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    followup_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)

    conversations: Mapped[list[Conversation]] = relationship(back_populates="contact")
    leads: Mapped[list[Lead]] = relationship(back_populates="contact")
    bookings: Mapped[list[Booking]] = relationship(back_populates="contact")
    enrolments: Mapped[list[Enrolment]] = relationship(back_populates="contact")
    verification_codes: Mapped[list[VerificationCode]] = relationship(back_populates="contact")

    def __repr__(self) -> str:
        return f"<Contact id={self.id} name={self.full_name!r} phone={self.phone_e164!r}>"


class Conversation(Base):
    """Conversation thread on WhatsApp or Website chat."""

    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint("channel IN ('whatsapp','web')", name="ck_conversations_channel"),
        CheckConstraint("status IN ('bot','human','closed')", name="ck_conversations_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("contacts.id"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(Text, nullable=False)
    chatwoot_conversation_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, unique=True, nullable=True
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, default="bot")
    handoff_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    handoff_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_inbound_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)

    contact: Mapped[Contact] = relationship(back_populates="conversations")
    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation", order_by="Message.id"
    )
    tickets: Mapped[list[Ticket]] = relationship(back_populates="conversation")

    def __repr__(self) -> str:
        return f"<Conversation id={self.id} channel={self.channel!r} status={self.status!r}>"


class Message(Base):
    """Individual message in a conversation (student, ai, staff, or system note)."""

    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint(
            "sender IN ('student','ai','staff','system')", name="ck_messages_sender"
        ),
    )

    id: Mapped[int] = mapped_column(BIGINT_ID, primary_key=True, autoincrement=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("conversations.id"), nullable=False, index=True
    )
    sender: Mapped[str] = mapped_column(Text, nullable=False)
    external_id: Mapped[Optional[str]] = mapped_column(Text, unique=True, nullable=True)
    body: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    model: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    provider: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    input_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_private: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")

    def __repr__(self) -> str:
        return f"<Message id={self.id} sender={self.sender!r}>"


class Course(Base):
    """Institute course with authoritative fees and delivery mode."""

    __tablename__ = "courses"
    __table_args__ = (
        CheckConstraint("mode IN ('online','onsite','hybrid')", name="ck_courses_mode"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[Optional[str]] = mapped_column(Text, nullable=True, index=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    eligibility: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    fee_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="PKR")
    duration_weeks: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    batches: Mapped[list[Batch]] = relationship(back_populates="course")
    demo_slots: Mapped[list[DemoSlot]] = relationship(back_populates="course")
    leads: Mapped[list[Lead]] = relationship(back_populates="course")

    def __repr__(self) -> str:
        return f"<Course code={self.code!r} name={self.name!r} fee={self.fee_amount} {self.currency}>"


class Batch(Base):
    """Scheduled course cohort with start date, timetable, and seat capacity."""

    __tablename__ = "batches"
    __table_args__ = (
        CheckConstraint("seats_total > 0", name="ck_batches_seats_total_pos"),
        CheckConstraint(
            "seats_taken >= 0 AND seats_taken <= seats_total",
            name="ck_batches_seats_taken_range",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("courses.id"), nullable=False, index=True
    )
    name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    schedule: Mapped[str] = mapped_column(Text, nullable=False)
    class_link: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    seats_total: Mapped[int] = mapped_column(Integer, nullable=False)
    seats_taken: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    course: Mapped[Course] = relationship(back_populates="batches")
    enrolments: Mapped[list[Enrolment]] = relationship(back_populates="batch")

    @property
    def seats_remaining(self) -> int:
        return max(0, self.seats_total - self.seats_taken)

    def __repr__(self) -> str:
        return f"<Batch id={self.id} starts_on={self.starts_on} seats={self.seats_taken}/{self.seats_total}>"


class Lead(Base):
    """Admissions lead record per (contact_id, course_id)."""

    __tablename__ = "leads"
    __table_args__ = (
        CheckConstraint(
            "stage IN ('new','qualified','demo_booked','attended','enrolled','lost')",
            name="ck_leads_stage",
        ),
        CheckConstraint(
            "score IS NULL OR score IN ('hot','warm','cold')",
            name="ck_leads_score",
        ),
        UniqueConstraint("contact_id", "course_id", name="uq_leads_contact_course"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("contacts.id"), nullable=False, index=True
    )
    course_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("courses.id"), nullable=True, index=True
    )
    education_level: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    preferred_time: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    city: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    stage: Mapped[str] = mapped_column(Text, nullable=False, default="new")
    score: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    consent_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    owner_staff: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now, onupdate=utc_now
    )

    contact: Mapped[Contact] = relationship(back_populates="leads")
    course: Mapped[Optional[Course]] = relationship(back_populates="leads")

    def __repr__(self) -> str:
        return f"<Lead id={self.id} stage={self.stage!r} score={self.score!r}>"


class DemoSlot(Base):
    """Scheduled demo class session with atomic seat capacity."""

    __tablename__ = "demo_slots"
    __table_args__ = (
        CheckConstraint("capacity > 0", name="ck_demo_slots_capacity_pos"),
        CheckConstraint(
            "booked >= 0 AND booked <= capacity", name="ck_demo_slots_booked_range"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("courses.id"), nullable=False, index=True
    )
    starts_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, index=True)
    duration_min: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    booked: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    meet_link: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    campus_address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    course: Mapped[Course] = relationship(back_populates="demo_slots")
    bookings: Mapped[list[Booking]] = relationship(back_populates="slot")

    @property
    def seats_remaining(self) -> int:
        return max(0, self.capacity - self.booked)

    def __repr__(self) -> str:
        return f"<DemoSlot id={self.id} starts_at={self.starts_at} booked={self.booked}/{self.capacity}>"


class Booking(Base):
    """Student demo class reservation."""

    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint(
            "status IN ('confirmed','cancelled','attended','no_show')",
            name="ck_bookings_status",
        ),
        Index(
            "one_active_booking",
            "slot_id",
            "contact_id",
            text("lower(attendee_name)"),
            unique=True,
            sqlite_where=text("status = 'confirmed'"),
            postgresql_where=text("status = 'confirmed'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    slot_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("demo_slots.id"), nullable=False, index=True
    )
    contact_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("contacts.id"), nullable=False, index=True
    )
    attendee_name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="confirmed")
    reminder_24h_sent_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    reminder_2h_sent_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    noshow_followup_sent_at: Mapped[Optional[datetime]] = mapped_column(
        UTCDateTime(), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)

    slot: Mapped[DemoSlot] = relationship(back_populates="bookings")
    contact: Mapped[Contact] = relationship(back_populates="bookings")

    def __repr__(self) -> str:
        return f"<Booking id={self.id} attendee={self.attendee_name!r} status={self.status!r}>"


class Enrolment(Base):
    """Enrolled student record (read-only access after identity verification)."""

    __tablename__ = "enrolments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("contacts.id"), nullable=False, index=True
    )
    batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("batches.id"), nullable=False, index=True
    )
    student_code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    fee_due: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False, default=Decimal("0.00"))
    status: Mapped[str] = mapped_column(Text, nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)

    contact: Mapped[Contact] = relationship(back_populates="enrolments")
    batch: Mapped[Batch] = relationship(back_populates="enrolments")

    def __repr__(self) -> str:
        return f"<Enrolment code={self.student_code!r} status={self.status!r} fee_due={self.fee_due}>"


class Ticket(Base):
    """Support ticket for complaints, refund requests, or certificate enquiries."""

    __tablename__ = "tickets"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("conversations.id"), nullable=False, index=True
    )
    category: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="open")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)

    conversation: Mapped[Conversation] = relationship(back_populates="tickets")

    def __repr__(self) -> str:
        return f"<Ticket id={self.id} category={self.category!r} status={self.status!r}>"


class AuditLog(Base):
    """Immutable audit trail for tool mutations, handoffs, and admin changes."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BIGINT_ID, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    entity: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    data: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON_DATA, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)

    def __repr__(self) -> str:
        return f"<AuditLog id={self.id} actor={self.actor!r} action={self.action!r}>"


class KBDocument(Base):
    """Versioned institute FAQ / policy document with content owner and review date."""

    __tablename__ = "kb_documents"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    owner: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    review_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)

    chunks: Mapped[list[KBChunk]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<KBDocument id={self.id} title={self.title!r} v{self.version}>"


class KBChunk(Base):
    """Indexed knowledge base text chunk with 384-dim multilingual embedding."""

    __tablename__ = "kb_chunks"

    id: Mapped[int] = mapped_column(BIGINT_ID, primary_key=True, autoincrement=True)
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("kb_documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[Optional[list[float]]] = mapped_column(EmbeddingVector(384), nullable=True)

    document: Mapped[KBDocument] = relationship(back_populates="chunks")

    def __repr__(self) -> str:
        return f"<KBChunk id={self.id} doc={self.document_id} idx={self.chunk_index}>"


class VerificationCode(Base):
    """Zero-cost OTP verification codes (SHA-256 hashed) for enrolled student support."""

    __tablename__ = "verification_codes"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("contacts.id"), nullable=False, index=True
    )
    phone_e164: Mapped[str] = mapped_column(Text, nullable=False)
    code_hash: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    verified_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)

    contact: Mapped[Contact] = relationship(back_populates="verification_codes")

    def __repr__(self) -> str:
        return f"<VerificationCode id={self.id} contact={self.contact_id} attempts={self.attempts}>"
