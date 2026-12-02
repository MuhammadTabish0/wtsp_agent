"""Business tools package for the admissions and student support agent."""

from app.tools.booking import book_demo, change_booking, format_pkt, list_demo_slots
from app.tools.catalogue import get_course, list_courses, search_knowledge
from app.tools.handoff import handoff_to_human
from app.tools.leads import compute_lead_score, save_lead
from app.tools.registry import (
    ToolContext,
    ToolExecutor,
    ToolRegistry,
    ToolResult,
    build_default_registry,
    get_openai_tools,
    write_audit_log,
)
from app.tools.support import (
    check_verification_code,
    create_ticket,
    get_my_enrolment,
    send_verification_code,
)

__all__ = [
    "ToolContext",
    "ToolExecutor",
    "ToolRegistry",
    "ToolResult",
    "build_default_registry",
    "get_openai_tools",
    "write_audit_log",
    "search_knowledge",
    "list_courses",
    "get_course",
    "save_lead",
    "compute_lead_score",
    "list_demo_slots",
    "book_demo",
    "change_booking",
    "format_pkt",
    "send_verification_code",
    "check_verification_code",
    "get_my_enrolment",
    "create_ticket",
    "handoff_to_human",
]
