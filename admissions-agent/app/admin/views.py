"""SQLAdmin panel setup at /admin with session authentication and RBAC roles (M10)."""

from __future__ import annotations

import hmac
import logging
from typing import Any

from fastapi import FastAPI
from starlette.requests import Request

from app.config import get_settings
from app.db.models import (
    AuditLog,
    Batch,
    Booking,
    Contact,
    Course,
    DemoSlot,
    Enrolment,
    KBDocument,
    Lead,
    Ticket,
)
from app.db.session import get_engine

logger = logging.getLogger(__name__)

try:
    from sqladmin import Admin, ModelView
    from sqladmin.authentication import AuthenticationBackend

    _SQLADMIN_AVAILABLE = True
except ImportError:  # pragma: no cover - optional in minimal environments
    Admin = None  # type: ignore[assignment]
    ModelView = object  # type: ignore[assignment,misc]
    AuthenticationBackend = object  # type: ignore[assignment,misc]
    _SQLADMIN_AVAILABLE = False


def _role_users() -> dict[str, tuple[str, str]]:
    """Map username -> (password, role) supporting admin, counsellor, and viewer."""
    settings = get_settings()
    return {
        settings.ADMIN_USERNAME: (settings.ADMIN_PASSWORD, "admin"),
        "counsellor": (settings.ADMIN_PASSWORD, "counsellor"),
        "viewer": (settings.ADMIN_PASSWORD, "viewer"),
    }


if _SQLADMIN_AVAILABLE:

    class AdminAuthBackend(AuthenticationBackend):
        """Session-based authentication for SQLAdmin with role support."""

        async def login(self, request: Request) -> bool:
            form = await request.form()
            username = str(form.get("username", "")).strip()
            password = str(form.get("password", ""))
            users = _role_users()
            expected = users.get(username)
            if expected is None or not hmac.compare_digest(password, expected[0]):
                return False

            role = expected[1]
            request.session.update(
                {
                    "token": f"{username}:{role}",
                    "staff_user": username,
                    "staff_role": role,
                }
            )
            return True

        async def logout(self, request: Request) -> bool:
            request.session.clear()
            return True

        async def authenticate(self, request: Request) -> bool:
            return bool(request.session.get("token"))

    class _RoleAwareModelView(ModelView):
        """Base view checking session authentication and RBAC role."""

        allowed_roles: tuple[str, ...] = ("admin", "counsellor", "viewer")

        def _role(self, request: Request) -> str:
            return str(request.session.get("staff_role", "viewer"))

        def is_accessible(self, request: Request) -> bool:
            if not request.session.get("token"):
                return False
            return self._role(request) in self.allowed_roles

        def is_visible(self, request: Request) -> bool:
            return self.is_accessible(request)

    class CourseAdmin(_RoleAwareModelView, model=Course):
        name = "Course"
        name_plural = "Courses"
        icon = "fa-solid fa-book"
        column_list = [Course.code, Course.name, Course.mode, Course.fee_amount, Course.currency, Course.duration_weeks, Course.active]
        column_searchable_list = [Course.code, Course.name, Course.category]
        column_sortable_list = [Course.code, Course.name, Course.fee_amount]

    class BatchAdmin(_RoleAwareModelView, model=Batch):
        name = "Batch"
        name_plural = "Batches"
        icon = "fa-solid fa-calendar-days"
        column_list = [Batch.name, Batch.course_id, Batch.starts_on, Batch.schedule, Batch.seats_total, Batch.seats_taken]

    class DemoSlotAdmin(_RoleAwareModelView, model=DemoSlot):
        name = "Demo Slot"
        name_plural = "Demo Slots"
        icon = "fa-solid fa-clock"
        column_list = [DemoSlot.course_id, DemoSlot.starts_at, DemoSlot.duration_min, DemoSlot.capacity, DemoSlot.booked, DemoSlot.meet_link]

    class LeadAdmin(_RoleAwareModelView, model=Lead):
        name = "Lead"
        name_plural = "Leads"
        icon = "fa-solid fa-user-plus"
        column_list = [Lead.contact_id, Lead.course_id, Lead.stage, Lead.score, Lead.city, Lead.source, Lead.owner_staff, Lead.created_at]
        column_sortable_list = [Lead.stage, Lead.score, Lead.created_at]

    class BookingAdmin(_RoleAwareModelView, model=Booking):
        name = "Booking"
        name_plural = "Bookings"
        icon = "fa-solid fa-ticket"
        column_list = [Booking.attendee_name, Booking.slot_id, Booking.status, Booking.reminder_24h_sent_at, Booking.reminder_2h_sent_at, Booking.created_at]

    class EnrolmentAdmin(_RoleAwareModelView, model=Enrolment):
        name = "Enrolment"
        name_plural = "Enrolments"
        icon = "fa-solid fa-graduation-cap"
        column_list = [Enrolment.student_code, Enrolment.contact_id, Enrolment.batch_id, Enrolment.fee_due, Enrolment.status]
        column_searchable_list = [Enrolment.student_code]

    class TicketAdmin(_RoleAwareModelView, model=Ticket):
        name = "Ticket"
        name_plural = "Tickets"
        icon = "fa-solid fa-headset"
        column_list = [Ticket.category, Ticket.summary, Ticket.status, Ticket.created_at]

    class KBDocumentAdmin(_RoleAwareModelView, model=KBDocument):
        name = "KB Document"
        name_plural = "KB Documents"
        icon = "fa-solid fa-file-lines"
        column_list = [KBDocument.title, KBDocument.owner, KBDocument.version, KBDocument.review_on, KBDocument.active]
        column_searchable_list = [KBDocument.title, KBDocument.owner]

    class ContactAdmin(_RoleAwareModelView, model=Contact):
        name = "Contact"
        name_plural = "Contacts"
        icon = "fa-solid fa-address-book"
        column_list = [Contact.full_name, Contact.phone_e164, Contact.phone_verified_at, Contact.preferred_language, Contact.opted_out_at, Contact.created_at]
        column_searchable_list = [Contact.full_name, Contact.phone_e164]

    class AuditLogAdmin(_RoleAwareModelView, model=AuditLog):
        name = "Audit Log"
        name_plural = "Audit Logs"
        icon = "fa-solid fa-shield-halved"
        allowed_roles = ("admin", "viewer")
        can_create = False
        can_edit = False
        can_delete = False
        column_list = [AuditLog.id, AuditLog.actor, AuditLog.action, AuditLog.entity, AuditLog.entity_id, AuditLog.created_at]
        column_default_sort = ("id", True)


def setup_admin(app: FastAPI, engine: Any | None = None) -> Any | None:
    """Mount SQLAdmin at ``/admin`` with session authentication and all 10 domain models."""
    if not _SQLADMIN_AVAILABLE:
        logger.warning("sqladmin is not installed; skipping /admin mount.")
        return None

    settings = get_settings()
    auth_backend = AdminAuthBackend(secret_key=settings.ADMIN_SECRET_KEY)
    db_engine = engine if engine is not None else get_engine()

    admin = Admin(
        app=app,
        engine=db_engine,
        title=f"{settings.INSTITUTE_NAME} Admin",
        base_url="/admin",
        authentication_backend=auth_backend,
    )

    for view_cls in (
        CourseAdmin,
        BatchAdmin,
        DemoSlotAdmin,
        LeadAdmin,
        BookingAdmin,
        EnrolmentAdmin,
        TicketAdmin,
        KBDocumentAdmin,
        ContactAdmin,
        AuditLogAdmin,
    ):
        admin.add_view(view_cls)

    return admin
