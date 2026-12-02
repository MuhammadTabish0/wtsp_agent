"""Celery application and Beat schedule for zero-cost Redis background jobs (M9)."""

from __future__ import annotations

import logging
from typing import Any, Callable

from app.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

try:
    from celery import Celery

    celery_app = Celery(
        "admissions_agent",
        broker=settings.REDIS_URL,
        backend=settings.REDIS_URL,
        include=["app.jobs.reminders"],
    )

    celery_app.conf.update(
        timezone=settings.INSTITUTE_TIMEZONE or "Asia/Karachi",
        enable_utc=True,
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        task_acks_late=True,
        worker_prefetch_multiplier=1,
        task_default_retry_delay=60,
        task_max_retries=3,
        beat_schedule={
            "send-demo-reminders-24h": {
                "task": "app.jobs.reminders.task_send_demo_reminders_24h",
                "schedule": 900.0,  # every 15 minutes
            },
            "send-demo-reminders-2h": {
                "task": "app.jobs.reminders.task_send_demo_reminders_2h",
                "schedule": 600.0,  # every 10 minutes
            },
            "send-noshow-followups": {
                "task": "app.jobs.reminders.task_send_noshow_followups",
                "schedule": 1800.0,  # every 30 minutes
            },
        },
    )
except ImportError:  # pragma: no cover - lightweight fallback when celery isn't installed
    logger.warning("Celery is not installed; exposing lightweight stub celery_app for local testing.")

    class _StubCelery:
        def __init__(self) -> None:
            self.conf: dict[str, Any] = {"beat_schedule": {}}

        def task(self, *args: Any, **kwargs: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
            def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
                return fn

            return decorator

    celery_app = _StubCelery()  # type: ignore[assignment]
