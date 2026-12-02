"""Tool registry, OpenAI-compatible JSON schemas, Pydantic v2 validation, and ToolExecutor.

Security invariant:
- Server-side `ToolContext(db, contact_id, conversation_id, channel, send_otp_fn, notify_staff_fn)`
  is ALWAYS injected by the server into every tool handler.
- The LLM NEVER supplies or overrides `contact_id`, `conversation_id`, or verification state.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog

logger = logging.getLogger(__name__)

# Keys owned exclusively by the server and stripped from any LLM tool arguments
_FORBIDDEN_LLM_KEYS = frozenset(
    {
        "contact_id",
        "conversation_id",
        "phone_verified_at",
        "verified",
        "is_verified",
        "ctx",
    }
)

_CNIC_RE = re.compile(r"\b\d{5}-\d{7}-\d\b")
_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,19}\b")


def _mask_sensitive_text(value: str) -> str:
    masked = _CNIC_RE.sub("[CNIC-MASKED]", value)
    masked = _CARD_RE.sub("[CARD-MASKED]", masked)
    return masked


def _sanitize_for_audit(payload: dict[str, Any]) -> dict[str, Any]:
    sanitized: dict[str, Any] = {}
    for key, val in payload.items():
        if key.lower() in ("code", "otp", "password", "secret", "token"):
            sanitized[key] = "[REDACTED]"
        elif isinstance(val, str):
            sanitized[key] = _mask_sensitive_text(val)
        elif isinstance(val, dict):
            sanitized[key] = _sanitize_for_audit(val)
        else:
            sanitized[key] = val
    return sanitized


@dataclass
class ToolContext:
    """Server-side execution context injected into every tool call."""

    db: AsyncSession
    contact_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    channel: str = "web"
    send_otp_fn: Callable[[str, str], Awaitable[bool]] | None = None
    notify_staff_fn: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None

    def __post_init__(self) -> None:
        if isinstance(self.contact_id, str):
            self.contact_id = uuid.UUID(self.contact_id)
        if isinstance(self.conversation_id, str):
            self.conversation_id = uuid.UUID(self.conversation_id)


class ToolResult(BaseModel):
    """Uniform structured result returned by all business tools."""

    ok: bool
    data: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None

    def to_json(self) -> str:
        return self.model_dump_json()


# ---------------------------------------------------------------------------
# Pydantic v2 Input Validation Schemas (all 12 tools)
# ---------------------------------------------------------------------------


class _ToolInputBase(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class SearchKnowledgeInput(_ToolInputBase):
    query: str = Field(..., min_length=1, max_length=500, description="Search query for institute FAQs and policies.")


class ListCoursesInput(_ToolInputBase):
    category: str | None = Field(default=None, max_length=100, description="Optional category filter (e.g. Programming, Design, Languages).")
    mode: Literal["online", "onsite", "hybrid"] | None = Field(default=None, description="Optional delivery mode filter.")


class GetCourseInput(_ToolInputBase):
    course_id: str = Field(..., min_length=1, max_length=100, description="Course UUID or course code.")


class SaveLeadInput(_ToolInputBase):
    name: str | None = Field(default=None, max_length=200, description="Student's full name.")
    phone: str | None = Field(default=None, max_length=60, description="Student's phone number or email.")
    course_id: str | None = Field(default=None, max_length=100, description="Course UUID or code of interest.")
    level: str | None = Field(
        default=None,
        max_length=100,
        validation_alias=AliasChoices("level", "education_level"),
        description="Student's current education level (e.g. Matric, Inter, BS).",
    )
    preferred_time: str | None = Field(default=None, max_length=100, description="Preferred class timing (e.g. Morning, Evening, Weekend).")
    city: str | None = Field(default=None, max_length=100, description="Student's city.")
    source: str | None = Field(default=None, max_length=100, description="How the student heard about the institute.")
    consent: bool = Field(default=False, description="True ONLY after the student explicitly agrees to saving details / follow-up.")
    intent: str | None = Field(default=None, max_length=100, description="Optional student intent (e.g. 'enrol', 'demo', 'info').")


class ListDemoSlotsInput(_ToolInputBase):
    course_id: str = Field(..., min_length=1, max_length=100, description="Course UUID or course code.")
    from_date: str | None = Field(default=None, max_length=40, description="Optional start date filter (YYYY-MM-DD in Pakistan time).")


class BookDemoInput(_ToolInputBase):
    slot_id: str = Field(..., min_length=1, max_length=100, description="UUID of the demo slot to book.")
    attendee_name: str = Field(..., min_length=1, max_length=200, description="Full name of the attendee.")


class ChangeBookingInput(_ToolInputBase):
    booking_id: str = Field(..., min_length=1, max_length=100, description="UUID of the existing booking.")
    action: Literal["cancel", "reschedule"] = Field(..., description="Whether to cancel or reschedule the booking.")
    new_slot_id: str | None = Field(default=None, max_length=100, description="Target demo slot UUID (required when action is 'reschedule').")


class SendVerificationCodeInput(_ToolInputBase):
    phone: str = Field(..., min_length=5, max_length=120, description="Phone number (or email) where the 6-digit OTP should be sent.")


class CheckVerificationCodeInput(_ToolInputBase):
    code: str = Field(..., min_length=4, max_length=12, description="The 6-digit one-time verification code provided by the student.")


class GetMyEnrolmentInput(_ToolInputBase):
    pass


class CreateTicketInput(_ToolInputBase):
    category: str = Field(..., min_length=1, max_length=100, description="Ticket category (e.g. complaint, refund, certificate, fee_query).")
    summary: str = Field(..., min_length=3, max_length=2000, description="Clear summary of the student's issue or request.")


class HandoffToHumanInput(_ToolInputBase):
    reason: str = Field(..., min_length=1, max_length=200, description="Short reason code for handoff (e.g. student_request, refund, unknown_answer, distress).")
    summary: str = Field(..., min_length=3, max_length=2000, description="Concise summary for staff covering what the student needs.")


# ---------------------------------------------------------------------------
# Tool Specification, Registry & Audit Logging
# ---------------------------------------------------------------------------

ToolHandler = Callable[..., Awaitable[ToolResult]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    handler: ToolHandler
    is_write: bool = False
    entity: str = "system"
    parameters_schema: dict[str, Any] = None  # type: ignore[assignment]

    def to_openai_definition(self) -> dict[str, Any]:
        params = self.parameters_schema
        if params is None:
            raw_schema = self.input_model.model_json_schema()
            params = {
                "type": "object",
                "properties": raw_schema.get("properties", {}),
                "required": raw_schema.get("required", []),
            }
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": params,
            },
        }


async def write_audit_log(
    db: AsyncSession,
    *,
    actor: str,
    action: str,
    entity: str,
    entity_id: str | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    """Persist an audit log entry for write actions."""
    entry = AuditLog(
        actor=actor,
        action=action,
        entity=entity,
        entity_id=entity_id,
        data=_sanitize_for_audit(data) if data else None,
    )
    db.add(entry)
    await db.commit()


class ToolRegistry:
    """Holds all registered business tools and generates OpenAI-compatible schemas."""

    def __init__(self, specs: list[ToolSpec] | None = None) -> None:
        self._specs: dict[str, ToolSpec] = {}
        if specs:
            for spec in specs:
                self.register(spec)

    def register(self, spec: ToolSpec) -> None:
        self._specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def list_names(self) -> list[str]:
        return list(self._specs.keys())

    def get_openai_tools(self) -> list[dict[str, Any]]:
        return [spec.to_openai_definition() for spec in self._specs.values()]

    @classmethod
    def default(cls) -> "ToolRegistry":
        return build_default_registry()


def build_default_registry() -> ToolRegistry:
    """Build the default registry containing all 12 admissions & support tools."""
    from app.tools.booking import book_demo, change_booking, list_demo_slots
    from app.tools.catalogue import get_course, list_courses, search_knowledge
    from app.tools.handoff import handoff_to_human
    from app.tools.leads import save_lead
    from app.tools.support import (
        check_verification_code,
        create_ticket,
        get_my_enrolment,
        send_verification_code,
    )

    specs = [
        ToolSpec(
            name="search_knowledge",
            description="Search the institute's knowledge base for FAQs, admission steps, eligibility, refund policy, and campus details. Never use this for exact fees or seat counts.",
            input_model=SearchKnowledgeInput,
            handler=search_knowledge,
            is_write=False,
            entity="kb_document",
            parameters_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Student question or keywords to search."},
                },
                "required": ["query"],
            },
        ),
        ToolSpec(
            name="list_courses",
            description="List active courses offered by the institute, optionally filtered by category or delivery mode (online, onsite, hybrid).",
            input_model=ListCoursesInput,
            handler=list_courses,
            is_write=False,
            entity="course",
            parameters_schema={
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "Optional category filter."},
                    "mode": {"type": "string", "enum": ["online", "onsite", "hybrid"], "description": "Optional class mode filter."},
                },
                "required": [],
            },
        ),
        ToolSpec(
            name="get_course",
            description="Get exact course details from the database: fee in PKR, duration, eligibility, upcoming batches, schedules, and remaining seats.",
            input_model=GetCourseInput,
            handler=get_course,
            is_write=False,
            entity="course",
            parameters_schema={
                "type": "object",
                "properties": {
                    "course_id": {"type": "string", "description": "Course UUID or course code."},
                },
                "required": ["course_id"],
            },
        ),
        ToolSpec(
            name="save_lead",
            description="Create or update the student's admissions lead profile. Only set consent=true after the student explicitly agrees.",
            input_model=SaveLeadInput,
            handler=save_lead,
            is_write=True,
            entity="lead",
            parameters_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Student's full name."},
                    "phone": {"type": "string", "description": "Student's phone number."},
                    "course_id": {"type": "string", "description": "Course UUID or code of interest."},
                    "level": {"type": "string", "description": "Education level (e.g. Matric, Intermediate, BS)."},
                    "preferred_time": {"type": "string", "description": "Preferred class timing (e.g. Morning, Evening, Weekend)."},
                    "city": {"type": "string", "description": "Student's city."},
                    "source": {"type": "string", "description": "Lead source (e.g. whatsapp, web, referral)."},
                    "consent": {"type": "boolean", "description": "True only if student explicitly consented to saving details / follow-up."},
                    "intent": {"type": "string", "description": "Optional intent such as 'enrol' if student asked to enrol."},
                },
                "required": [],
            },
        ),
        ToolSpec(
            name="list_demo_slots",
            description="List upcoming open demo class slots for a course, shown in Pakistan time (Asia/Karachi).",
            input_model=ListDemoSlotsInput,
            handler=list_demo_slots,
            is_write=False,
            entity="demo_slot",
            parameters_schema={
                "type": "object",
                "properties": {
                    "course_id": {"type": "string", "description": "Course UUID or course code."},
                    "from_date": {"type": "string", "description": "Optional start date (YYYY-MM-DD in PKT)."},
                },
                "required": ["course_id"],
            },
        ),
        ToolSpec(
            name="book_demo",
            description="Reserve a seat in a demo class slot after confirming course, date, and time with the student. Safe to retry.",
            input_model=BookDemoInput,
            handler=book_demo,
            is_write=True,
            entity="booking",
            parameters_schema={
                "type": "object",
                "properties": {
                    "slot_id": {"type": "string", "description": "Demo slot UUID."},
                    "attendee_name": {"type": "string", "description": "Full name of the student attending the demo."},
                },
                "required": ["slot_id", "attendee_name"],
            },
        ),
        ToolSpec(
            name="change_booking",
            description="Cancel or reschedule an existing confirmed demo booking belonging to this student.",
            input_model=ChangeBookingInput,
            handler=change_booking,
            is_write=True,
            entity="booking",
            parameters_schema={
                "type": "object",
                "properties": {
                    "booking_id": {"type": "string", "description": "Existing booking UUID."},
                    "action": {"type": "string", "enum": ["cancel", "reschedule"], "description": "Action to perform."},
                    "new_slot_id": {"type": "string", "description": "New demo slot UUID (required for reschedule)."},
                },
                "required": ["booking_id", "action"],
            },
        ),
        ToolSpec(
            name="send_verification_code",
            description="Send a 6-digit one-time verification code to verify the student's identity before sharing enrolment or fee details.",
            input_model=SendVerificationCodeInput,
            handler=send_verification_code,
            is_write=True,
            entity="verification_code",
            parameters_schema={
                "type": "object",
                "properties": {
                    "phone": {"type": "string", "description": "Student's phone number or email address."},
                },
                "required": ["phone"],
            },
        ),
        ToolSpec(
            name="check_verification_code",
            description="Verify the 6-digit one-time code entered by the student. The server decides whether verification succeeded.",
            input_model=CheckVerificationCodeInput,
            handler=check_verification_code,
            is_write=True,
            entity="verification_code",
            parameters_schema={
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "6-digit OTP entered by the student."},
                },
                "required": ["code"],
            },
        ),
        ToolSpec(
            name="get_my_enrolment",
            description="Get the verified student's own class timetable, class link, and read-only fee due status. Requires completed identity verification.",
            input_model=GetMyEnrolmentInput,
            handler=get_my_enrolment,
            is_write=False,
            entity="enrolment",
            parameters_schema={
                "type": "object",
                "properties": {},
                "required": [],
            },
        ),
        ToolSpec(
            name="create_ticket",
            description="Create a staff support ticket for complaints, refund inquiries, or certificate requests.",
            input_model=CreateTicketInput,
            handler=create_ticket,
            is_write=True,
            entity="ticket",
            parameters_schema={
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "Category such as complaint, refund, certificate."},
                    "summary": {"type": "string", "description": "Summary of the student's issue or request."},
                },
                "required": ["category", "summary"],
            },
        ),
        ToolSpec(
            name="handoff_to_human",
            description="Hand the conversation over to a human staff member and stop AI replies. Use when student asks for a person, answer is unknown, refund/complaint arises, or distress occurs.",
            input_model=HandoffToHumanInput,
            handler=handoff_to_human,
            is_write=True,
            entity="conversation",
            parameters_schema={
                "type": "object",
                "properties": {
                    "reason": {"type": "string", "description": "Short reason for handoff."},
                    "summary": {"type": "string", "description": "Brief summary for staff."},
                },
                "required": ["reason", "summary"],
            },
        ),
    ]
    return ToolRegistry(specs)


def get_openai_tools() -> list[dict[str, Any]]:
    """Return OpenAI-compatible JSON tool definitions for all 12 tools."""
    return build_default_registry().get_openai_tools()


def _extract_entity_id(data: dict[str, Any]) -> str | None:
    for key in ("booking_id", "lead_id", "ticket_id", "conversation_id", "course_id"):
        if key in data and data[key]:
            return str(data[key])
    return None


class ToolExecutor:
    """Validates LLM arguments, injects server-side ToolContext, runs tools, and writes audit logs."""

    def __init__(
        self,
        ctx: ToolContext | None = None,
        registry: ToolRegistry | None = None,
    ) -> None:
        self.ctx = ctx
        self.registry = registry or build_default_registry()

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return self.registry.get_openai_tools()

    def get_openai_tools(self) -> list[dict[str, Any]]:
        return self.registry.get_openai_tools()

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any] | str | None = None,
        ctx: ToolContext | None = None,
    ) -> ToolResult:
        """Execute a registered tool with strict server-side context injection."""
        active_ctx = ctx or self.ctx
        if active_ctx is None:
            return ToolResult(ok=False, error="Server ToolContext is required to execute tools.")

        spec = self.registry.get(name)
        if spec is None:
            return ToolResult(ok=False, error=f"Unknown tool '{name}'.")

        # Parse JSON string arguments if provided by an OpenAI-compatible tool call
        raw_args: dict[str, Any]
        if arguments is None:
            raw_args = {}
        elif isinstance(arguments, str):
            stripped = arguments.strip()
            if not stripped:
                raw_args = {}
            else:
                try:
                    parsed = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    return ToolResult(ok=False, error=f"Malformed JSON tool arguments: {exc}")
                if not isinstance(parsed, dict):
                    return ToolResult(ok=False, error="Tool arguments must be a JSON object.")
                raw_args = parsed
        elif isinstance(arguments, dict):
            raw_args = dict(arguments)
        else:
            return ToolResult(ok=False, error="Tool arguments must be a dictionary or JSON string.")

        # SECURITY: Strip any server-owned identity/context fields from LLM arguments
        for forbidden in _FORBIDDEN_LLM_KEYS:
            if forbidden in raw_args:
                logger.warning(
                    "Stripped forbidden LLM argument '%s' from tool '%s' (contact=%s)",
                    forbidden,
                    name,
                    active_ctx.contact_id,
                )
                raw_args.pop(forbidden, None)

        # Validate inputs with Pydantic v2
        try:
            validated = spec.input_model.model_validate(raw_args)
        except ValidationError as exc:
            return ToolResult(ok=False, error=f"Invalid tool arguments for '{name}': {exc}")

        validated_kwargs = validated.model_dump()

        # Execute tool handler with server-injected active_ctx
        try:
            result = await spec.handler(active_ctx, **validated_kwargs)
        except Exception as exc:
            logger.exception("Unhandled error in tool '%s': %s", name, exc)
            return ToolResult(ok=False, error=f"Tool '{name}' encountered an internal error.")

        # Audit log write operations
        if spec.is_write and result.ok:
            try:
                await write_audit_log(
                    active_ctx.db,
                    actor=f"ai_tool:contact:{active_ctx.contact_id}",
                    action=name,
                    entity=spec.entity,
                    entity_id=_extract_entity_id(result.data),
                    data={
                        "channel": active_ctx.channel,
                        "conversation_id": str(active_ctx.conversation_id)
                        if active_ctx.conversation_id
                        else None,
                        "arguments": validated_kwargs,
                    },
                )
            except Exception as exc:
                logger.warning("Failed to write audit log for tool '%s': %s", name, exc)

        return result
