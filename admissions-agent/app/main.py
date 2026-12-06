"""FastAPI application entrypoint wiring gateway, zero-cost channels, staff inbox, analytics, and SQLAdmin."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.middleware.sessions import SessionMiddleware

from app.admin.analytics import router as analytics_router
from app.admin.auth import authenticate_staff
from app.admin.staff_inbox import router as staff_router
from app.admin.views import setup_admin
from app.channels.web_widget import router as web_widget_router
from app.config import get_settings
from app.db.session import close_db, get_db, get_engine, init_db
from app.gateway.dedup import get_deduplicator
from app.gateway.locks import get_lock_manager
from app.gateway.rate_limit import get_contact_rate_limiter, get_widget_rate_limiter
from app.gateway.webhooks import router as webhooks_router

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


async def _try_connect_redis(redis_url: str) -> Any | None:
    """Connect to Redis if available; gracefully return None to use in-memory fallbacks."""
    if not redis_url:
        return None
    try:
        import redis.asyncio as aioredis

        client = aioredis.from_url(redis_url, decode_responses=True, socket_connect_timeout=1.5)
        await client.ping()
        return client
    except Exception as exc:
        logger.info("Redis not reachable (%s); using in-memory gateway fallbacks.", exc)
        return None


_PLACEHOLDER_SECRETS = {
    "changeme123",
    "change-this-strong-password",
    "dev-admin-secret-key-change-in-production",
    "change-this-random-64-char-secret-key",
    "dev-webhook-secret",
    "change-this-webhook-secret",
}


def _check_default_secrets(settings: Any) -> None:
    """Refuse to start in production with placeholder passwords or secrets."""
    weak = [
        name
        for name in ("ADMIN_PASSWORD", "ADMIN_SECRET_KEY", "WEBHOOK_SECRET")
        if getattr(settings, name, "") in _PLACEHOLDER_SECRETS
    ]
    if not weak:
        return
    msg = f"Placeholder values still set for: {', '.join(weak)}. Change them in .env."
    if settings.APP_ENV == "production":
        raise RuntimeError(msg)
    logger.warning(msg)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    _check_default_secrets(settings)
    await init_db()

    redis_client = None
    if settings.APP_ENV not in ("test", "testing") and settings.REDIS_URL:
        redis_client = await _try_connect_redis(settings.REDIS_URL)
        if redis_client is not None:
            get_deduplicator().set_redis(redis_client)
            get_lock_manager().set_redis(redis_client)
            get_contact_rate_limiter().set_redis(redis_client)
            get_widget_rate_limiter().set_redis(redis_client)

    app.state.redis = redis_client
    try:
        yield
    finally:
        if redis_client is not None:
            try:
                await redis_client.aclose()
            except Exception:
                pass
        await close_db()


def create_app() -> FastAPI:
    settings = get_settings()

    application = FastAPI(
        title=settings.APP_NAME,
        description="Zero-Cost ($0/month) AI Student Support & Admissions Agent",
        version="1.0.0",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        # The embeddable widget never sends cookies; staff/admin cookies must not
        # be usable from other sites.
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.add_middleware(
        SessionMiddleware,
        secret_key=settings.ADMIN_SECRET_KEY,
    )

    # Core API & Webhook Routers
    application.include_router(webhooks_router)
    application.include_router(web_widget_router)
    application.include_router(staff_router)
    application.include_router(analytics_router)

    # Static assets (embeddable widget.js, demo.html, staff_inbox.html, styles.css)
    if STATIC_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/healthz", tags=["system"])
    async def healthz(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
        db_ok = True
        try:
            await db.execute(text("SELECT 1"))
        except Exception:
            db_ok = False
        return {
            "status": "ok" if db_ok else "degraded",
            "database": "ok" if db_ok else "error",
            "institute": settings.INSTITUTE_NAME,
            "assistant": settings.ASSISTANT_NAME,
            "monthly_cost_usd": 0.0,
        }

    @application.get("/", include_in_schema=False)
    async def demo_page() -> Any:
        demo_file = STATIC_DIR / "demo.html"
        if demo_file.exists():
            return FileResponse(str(demo_file))
        return JSONResponse(
            {
                "app": settings.APP_NAME,
                "status": "running",
                "endpoints": ["/healthz", "/staff", "/admin", "/api/chat/session"],
            }
        )

    @application.get("/staff", include_in_schema=False)
    async def staff_inbox_page(request: Request) -> Any:
        # Ask the browser for credentials here; it then reuses them for the
        # page's /api/staff/* and /api/analytics/* calls. A /admin login works too.
        authenticate_staff(request)
        staff_file = STATIC_DIR / "staff_inbox.html"
        if staff_file.exists():
            return FileResponse(str(staff_file))
        return JSONResponse({"detail": "Staff inbox UI not found"}, status_code=404)

    # Mount SQLAdmin panel at /admin
    try:
        setup_admin(application, engine=get_engine())
    except Exception as exc:
        logger.warning("Could not mount SQLAdmin during startup: %s", exc)

    return application


app = create_app()
