"""Async SQLAlchemy 2.0 engine, session factory, and DB lifecycle helpers.

Supports PostgreSQL (asyncpg) in production and SQLite (aiosqlite, file or :memory:)
for fast local development and pytest suites.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Optional

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool

from app.config import settings


class Base(DeclarativeBase):
    """Shared SQLAlchemy declarative base for all ORM models."""


_engine: Optional[AsyncEngine] = None
_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


def _build_engine(database_url: str) -> AsyncEngine:
    """Create a dialect-aware async SQLAlchemy engine."""
    is_sqlite = database_url.lower().startswith("sqlite")

    if is_sqlite:
        kwargs: dict = {
            "echo": settings.DEBUG,
            "connect_args": {"check_same_thread": False},
        }
        if ":memory:" in database_url:
            kwargs["poolclass"] = StaticPool
        engine = create_async_engine(database_url, **kwargs)

        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=5000")
            finally:
                cursor.close()

        return engine

    return create_async_engine(
        database_url,
        echo=settings.DEBUG,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
    )


def get_engine(database_url: Optional[str] = None) -> AsyncEngine:
    """Return the singleton AsyncEngine, or build a dedicated engine for a custom URL."""
    global _engine
    if database_url is not None:
        return _build_engine(database_url)
    if _engine is None:
        _engine = _build_engine(settings.DATABASE_URL)
    return _engine


def get_session_factory(engine: Optional[AsyncEngine] = None) -> async_sessionmaker[AsyncSession]:
    """Return an async_sessionmaker bound to the given or default engine."""
    global _session_factory
    if engine is not None:
        return async_sessionmaker(
            bind=engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return _session_factory


def AsyncSessionLocal() -> AsyncSession:
    """Create a new AsyncSession bound to the active default engine."""
    return get_session_factory()()


def reset_engine(database_url: Optional[str] = None) -> AsyncEngine:
    """Reset the cached engine & session factory (useful in tests)."""
    global _engine, _session_factory
    _engine = _build_engine(database_url or settings.DATABASE_URL)
    _session_factory = async_sessionmaker(
        bind=_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return _engine


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an AsyncSession per request."""
    session = AsyncSessionLocal()
    try:
        yield session
    finally:
        await session.close()


async def init_db(engine: Optional[AsyncEngine] = None) -> None:
    """Initialize database schema (creates pgvector extension on PostgreSQL when available)."""
    import app.db.models  # noqa: F401  # ensure all models are registered on Base.metadata

    target_engine = engine or get_engine()
    async with target_engine.begin() as conn:
        if target_engine.dialect.name == "postgresql":
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)


async def close_db() -> None:
    """Dispose the active async engine cleanly on shutdown."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
