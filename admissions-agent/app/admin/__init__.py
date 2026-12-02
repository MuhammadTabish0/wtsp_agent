"""Admin panel (SQLAdmin), Staff Handoff Inbox API, and zero-cost Analytics."""

from app.admin.analytics import router as analytics_router
from app.admin.staff_inbox import notify_staff, router as staff_router
from app.admin.views import setup_admin

__all__ = ["analytics_router", "notify_staff", "setup_admin", "staff_router"]
