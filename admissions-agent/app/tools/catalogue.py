"""Course catalogue and knowledge base search tools (M4).

Rule: fees, dates, batches, and seat counts ALWAYS come from the database,
never from vector search results or model memory.
"""

from __future__ import annotations

import logging
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Batch, Course, KBDocument
from app.tools.registry import ToolContext, ToolResult

logger = logging.getLogger(__name__)


def _format_money(amount: Decimal | float | int, currency: str = "PKR") -> str:
    val = float(amount)
    if val.is_integer():
        return f"{currency} {int(val):,}"
    return f"{currency} {val:,.2f}"


async def resolve_course(
    db: AsyncSession,
    course_id_or_code: str,
    *,
    active_only: bool = True,
) -> Course | None:
    """Resolve a Course by UUID, course code, or exact name (case-insensitive)."""
    raw = (course_id_or_code or "").strip()
    if not raw:
        return None

    stmt = select(Course)
    if active_only:
        stmt = stmt.where(Course.active.is_(True))

    parsed_uuid: uuid.UUID | None = None
    try:
        parsed_uuid = uuid.UUID(raw)
    except ValueError:
        parsed_uuid = None

    if parsed_uuid is not None:
        res = await db.execute(stmt.where(Course.id == parsed_uuid))
        course = res.scalar_one_or_none()
        if course is not None:
            return course

    lowered = raw.lower()
    res = await db.execute(
        stmt.where(
            or_(
                func.lower(Course.code) == lowered,
                func.lower(Course.name) == lowered,
            )
        )
    )
    return res.scalar_one_or_none()


async def search_knowledge(
    ctx: ToolContext,
    query: str,
    top_k: int = 5,
) -> ToolResult:
    """Search institute FAQs, admission steps, eligibility, and policies."""
    cleaned = (query or "").strip()
    if not cleaned:
        return ToolResult(ok=False, error="Search query must not be empty.")

    try:
        from app.knowledge.search import search_knowledge as kb_search

        results = await kb_search(ctx.db, query=cleaned, top_k=top_k)
        return ToolResult(
            ok=True,
            data={
                "query": cleaned,
                "count": len(results),
                "results": results,
            },
        )
    except ImportError:
        logger.warning("app.knowledge.search not available; using basic SQL fallback.")
    except Exception as exc:
        logger.exception("Knowledge search failed: %s", exc)
        return ToolResult(ok=False, error=f"Knowledge search error: {exc}")

    # Fallback direct SQL search on active KBDocument rows
    terms = [t for t in cleaned.lower().split() if len(t) >= 2]
    stmt = select(KBDocument).where(KBDocument.active.is_(True))
    res = await ctx.db.execute(stmt)
    docs = list(res.scalars().all())
    scored: list[tuple[float, KBDocument]] = []
    for doc in docs:
        haystack = f"{doc.title} {doc.body}".lower()
        hits = sum(1 for t in terms if t in haystack) if terms else (1 if cleaned.lower() in haystack else 0)
        if hits > 0:
            scored.append((hits / max(len(terms), 1), doc))
    scored.sort(key=lambda item: item[0], reverse=True)

    fallback_results: list[dict[str, Any]] = [
        {
            "document_id": str(doc.id),
            "title": doc.title,
            "content": doc.body,
            "score": round(score, 4),
            "owner": doc.owner,
            "version": doc.version,
        }
        for score, doc in scored[:top_k]
    ]
    return ToolResult(
        ok=True,
        data={
            "query": cleaned,
            "count": len(fallback_results),
            "results": fallback_results,
        },
    )


async def list_courses(
    ctx: ToolContext,
    category: str | None = None,
    mode: str | None = None,
) -> ToolResult:
    """List active courses from the database with optional category/mode filters."""
    stmt = select(Course).where(Course.active.is_(True))

    if category:
        cat_clean = category.strip().lower()
        stmt = stmt.where(func.lower(Course.category).contains(cat_clean))

    if mode:
        mode_clean = mode.strip().lower()
        stmt = stmt.where(func.lower(Course.mode) == mode_clean)

    stmt = stmt.order_by(Course.name.asc())
    res = await ctx.db.execute(stmt)
    courses = list(res.scalars().all())

    items: list[dict[str, Any]] = []
    for c in courses:
        items.append(
            {
                "course_id": str(c.id),
                "code": c.code,
                "name": c.name,
                "category": c.category,
                "mode": c.mode,
                "fee_amount": float(c.fee_amount),
                "currency": c.currency,
                "fee_formatted": _format_money(c.fee_amount, c.currency),
                "duration_weeks": c.duration_weeks,
                "eligibility": c.eligibility,
                "description": c.description,
            }
        )

    return ToolResult(
        ok=True,
        data={
            "count": len(items),
            "courses": items,
        },
    )


async def get_course(
    ctx: ToolContext,
    course_id: str,
) -> ToolResult:
    """Return exact fees (PKR), duration, eligibility, batches, and remaining seats from DB."""
    course = await resolve_course(ctx.db, course_id, active_only=True)
    if course is None:
        return ToolResult(
            ok=False,
            error=f"Active course not found for identifier '{course_id}'.",
        )

    batch_stmt = (
        select(Batch)
        .where(Batch.course_id == course.id)
        .order_by(Batch.starts_on.asc())
    )
    batch_res = await ctx.db.execute(batch_stmt)
    batches = list(batch_res.scalars().all())

    batch_list: list[dict[str, Any]] = []
    for b in batches:
        seats_remaining = max(0, int(b.seats_total) - int(b.seats_taken))
        batch_list.append(
            {
                "batch_id": str(b.id),
                "name": b.name,
                "starts_on": b.starts_on.isoformat(),
                "schedule": b.schedule,
                "seats_total": int(b.seats_total),
                "seats_taken": int(b.seats_taken),
                "seats_remaining": seats_remaining,
            }
        )

    return ToolResult(
        ok=True,
        data={
            "course_id": str(course.id),
            "code": course.code,
            "name": course.name,
            "category": course.category,
            "description": course.description,
            "eligibility": course.eligibility,
            "mode": course.mode,
            "fee_amount": float(course.fee_amount),
            "currency": course.currency,
            "fee_formatted": _format_money(course.fee_amount, course.currency),
            "duration_weeks": course.duration_weeks,
            "batches": batch_list,
        },
    )
