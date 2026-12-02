"""Hybrid knowledge search (full-text + vector cosine) and small-FAQ helper."""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import KBChunk, KBDocument
from app.knowledge.embeddings import (
    EmbeddingProvider,
    cosine_similarity,
    get_embedding_provider,
)

logger = logging.getLogger(__name__)

_WORD_RE = re.compile(r"[\w\u0600-\u06FF]+", re.UNICODE)
_STOPWORDS = frozenset(
    {
        "the",
        "is",
        "are",
        "a",
        "an",
        "of",
        "in",
        "on",
        "to",
        "for",
        "and",
        "or",
        "what",
        "how",
        "do",
        "you",
        "i",
        "me",
        "my",
        "can",
        "hai",
        "hain",
        "ka",
        "ki",
        "ke",
        "kya",
        "mein",
        "ko",
        "se",
    }
)


def estimate_tokens(content: str) -> int:
    """Approximate token count (conservative ~4 chars/token)."""
    if not content:
        return 0
    return max(1, (len(content) + 3) // 4)


def _get_default_faq_budget() -> int:
    try:
        from app.config import get_settings

        return int(get_settings().FAQ_INLINE_TOKEN_BUDGET)
    except Exception:
        return 20000


async def get_small_faq_text(
    db: AsyncSession,
    *,
    max_tokens: int | None = None,
) -> str | None:
    """Return combined active KB document text if within token budget (<20k tokens).

    Returns `None` when no active documents exist or when total size exceeds `max_tokens`,
    signaling the agent to rely on `search_knowledge` instead of inline prompt text.
    """
    budget = max_tokens if max_tokens is not None else _get_default_faq_budget()
    result = await db.execute(
        select(KBDocument)
        .where(KBDocument.active.is_(True))
        .order_by(KBDocument.title.asc())
    )
    docs = list(result.scalars().all())
    if not docs:
        return None

    sections = [f"### {doc.title}\n{doc.body.strip()}" for doc in docs if doc.body]
    combined = "\n\n".join(sections).strip()
    if not combined:
        return None

    if estimate_tokens(combined) <= budget:
        return combined
    return None


def _lexical_score(query: str, title: str, content: str) -> float:
    """Compute a multilingual (English/Roman Urdu/Urdu) lexical relevance score in [0, 1]."""
    q_tokens = [t for t in _WORD_RE.findall(query.lower()) if t not in _STOPWORDS and len(t) > 1]
    if not q_tokens:
        q_tokens = _WORD_RE.findall(query.lower())
    if not q_tokens:
        return 0.0

    title_lower = title.lower()
    body_lower = content.lower()
    combined_tokens = set(_WORD_RE.findall(f"{title_lower} {body_lower}"))

    hits = 0.0
    for tok in q_tokens:
        if tok in combined_tokens:
            hits += 1.0
            if tok in title_lower:
                hits += 0.35
        elif len(tok) >= 4 and (tok in title_lower or tok in body_lower):
            # Prefix/substring match for Roman Urdu spelling variants
            hits += 0.6

    score = hits / (len(q_tokens) * 1.35)
    return min(1.0, score)


def _is_postgres(db: AsyncSession) -> bool:
    try:
        bind = db.get_bind()
        return bind is not None and bind.dialect.name == "postgresql"
    except Exception:
        return False


async def _postgres_hybrid_search(
    db: AsyncSession,
    query: str,
    query_vec: list[float],
    top_k: int,
) -> list[dict[str, Any]]:
    """Run native PostgreSQL full-text + pgvector cosine hybrid search."""
    vec_literal = "[" + ",".join(f"{v:.6f}" for v in query_vec) + "]"
    sql = text(
        """
        SELECT
            d.id::text AS document_id,
            d.title AS title,
            c.content AS content,
            d.owner AS owner,
            d.version AS version,
            (
                0.45 * COALESCE(
                    ts_rank_cd(to_tsvector('simple', d.title || ' ' || c.content),
                               plainto_tsquery('simple', :query)),
                    0.0
                )
                + 0.55 * CASE
                    WHEN c.embedding IS NOT NULL
                    THEN GREATEST(0.0, 1.0 - (c.embedding <=> CAST(:qvec AS vector)))
                    ELSE 0.0
                END
            ) AS score
        FROM kb_chunks c
        JOIN kb_documents d ON d.id = c.document_id
        WHERE d.active = TRUE
        ORDER BY score DESC
        LIMIT :top_k
        """
    )
    rows = (await db.execute(sql, {"query": query, "qvec": vec_literal, "top_k": top_k})).mappings().all()
    return [
        {
            "document_id": str(r["document_id"]),
            "title": str(r["title"]),
            "content": str(r["content"]),
            "score": round(float(r["score"] or 0.0), 4),
            "owner": str(r["owner"]),
            "version": int(r["version"]),
        }
        for r in rows
        if float(r["score"] or 0.0) > 0.05
    ]


async def search_knowledge(
    db: AsyncSession,
    query: str,
    top_k: int = 5,
    embedding_provider: EmbeddingProvider | None = None,
) -> list[dict[str, Any]]:
    """Hybrid full-text + vector cosine search over active KB chunks and documents.

    Uses PostgreSQL FTS + pgvector when running on PostgreSQL, and pure Python
    lexical + cosine similarity on SQLite (or when pgvector is unavailable).
    """
    clean_query = (query or "").strip()
    if not clean_query or top_k <= 0:
        return []

    provider = embedding_provider or get_embedding_provider()
    query_vec = provider.embed_text(clean_query, is_query=True)

    if _is_postgres(db):
        try:
            pg_results = await _postgres_hybrid_search(db, clean_query, query_vec, top_k)
            if pg_results:
                return pg_results
        except Exception as exc:
            logger.debug("Falling back from native Postgres hybrid search: %s", exc)

    # Portable SQLite / ORM hybrid search
    stmt = (
        select(KBChunk, KBDocument)
        .join(KBDocument, KBChunk.document_id == KBDocument.id)
        .where(KBDocument.active.is_(True))
    )
    chunk_rows = (await db.execute(stmt)).all()

    scored: list[dict[str, Any]] = []
    docs_with_chunks: set[Any] = set()

    for chunk, doc in chunk_rows:
        docs_with_chunks.add(doc.id)
        lex = _lexical_score(clean_query, doc.title, chunk.content)
        chunk_vec = chunk.embedding
        if not chunk_vec:
            chunk_vec = provider.embed_text(f"{doc.title}\n{chunk.content}", is_query=False)
        sem = max(0.0, cosine_similarity(query_vec, chunk_vec))
        hybrid = 0.50 * lex + 0.50 * sem
        if (lex > 0.0 and hybrid >= 0.08) or sem >= 0.30:
            scored.append(
                {
                    "document_id": str(doc.id),
                    "title": doc.title,
                    "content": chunk.content,
                    "score": round(hybrid, 4),
                    "owner": doc.owner,
                    "version": doc.version,
                }
            )

    # Also score any active KBDocument that hasn't been chunked yet (helpful in unit tests)
    doc_stmt = select(KBDocument).where(KBDocument.active.is_(True))
    all_active_docs = (await db.execute(doc_stmt)).scalars().all()
    for doc in all_active_docs:
        if doc.id in docs_with_chunks:
            continue
        lex = _lexical_score(clean_query, doc.title, doc.body)
        doc_vec = provider.embed_text(f"{doc.title}\n{doc.body}", is_query=False)
        sem = max(0.0, cosine_similarity(query_vec, doc_vec))
        hybrid = 0.50 * lex + 0.50 * sem
        if (lex > 0.0 and hybrid >= 0.08) or sem >= 0.30:
            scored.append(
                {
                    "document_id": str(doc.id),
                    "title": doc.title,
                    "content": doc.body,
                    "score": round(hybrid, 4),
                    "owner": doc.owner,
                    "version": doc.version,
                }
            )

    scored.sort(key=lambda item: item["score"], reverse=True)
    return scored[:top_k]
