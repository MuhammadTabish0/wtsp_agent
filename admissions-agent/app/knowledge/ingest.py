"""Document chunking and ingestion pipeline for the knowledge base."""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import KBChunk, KBDocument
from app.knowledge.embeddings import EmbeddingProvider, get_embedding_provider


def chunk_text(
    text: str,
    *,
    chunk_size: int = 800,
    chunk_overlap: int = 120,
) -> list[str]:
    """Split a document into overlapping paragraph/sentence-aware chunks."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]

    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
    chunks: list[str] = []
    current = ""

    for para in paragraphs:
        if len(para) > chunk_size:
            if current:
                chunks.append(current)
                current = ""
            # Slice oversized paragraph with overlap
            start = 0
            step = max(1, chunk_size - chunk_overlap)
            while start < len(para):
                piece = para[start : start + chunk_size].strip()
                if piece:
                    chunks.append(piece)
                start += step
            continue

        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= chunk_size:
            current = candidate
        else:
            if current:
                chunks.append(current)
            # Carry tail overlap into next chunk if small enough
            overlap_prefix = current[-chunk_overlap:].strip() if (current and chunk_overlap > 0) else ""
            if overlap_prefix and len(overlap_prefix) + len(para) + 2 <= chunk_size:
                current = f"{overlap_prefix}\n{para}"
            else:
                current = para

    if current:
        chunks.append(current)
    return chunks


async def ingest_document(
    db: AsyncSession,
    *,
    title: str,
    body: str,
    owner: str,
    version: int = 1,
    review_on: date | None = None,
    active: bool = True,
    document_id: uuid.UUID | None = None,
    chunk_size: int = 800,
    chunk_overlap: int = 120,
    embedding_provider: EmbeddingProvider | None = None,
    commit: bool = False,
) -> KBDocument:
    """Create or update a `KBDocument` and index its embedded `KBChunk` rows."""
    provider = embedding_provider or get_embedding_provider()

    doc: KBDocument | None = None
    if document_id is not None:
        doc = await db.get(KBDocument, document_id)

    if doc is None:
        doc = KBDocument(
            id=document_id or uuid.uuid4(),
            title=title.strip(),
            body=body.strip(),
            owner=owner.strip(),
            version=version,
            review_on=review_on,
            active=active,
        )
        db.add(doc)
        await db.flush()
    else:
        doc.title = title.strip()
        doc.body = body.strip()
        doc.owner = owner.strip()
        doc.version = version
        doc.review_on = review_on
        doc.active = active
        await db.execute(delete(KBChunk).where(KBChunk.document_id == doc.id))
        await db.flush()

    raw_chunks = chunk_text(doc.body, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    if not raw_chunks:
        raw_chunks = [doc.title]

    # Prefix chunks with title so semantic & lexical retrieval retains document context
    indexed_texts = [f"{doc.title}\n{c}" if doc.title not in c else c for c in raw_chunks]
    vectors = provider.embed_texts(indexed_texts, is_query=False)

    for idx, (chunk_str, vec) in enumerate(zip(raw_chunks, vectors)):
        db.add(
            KBChunk(
                document_id=doc.id,
                chunk_index=idx,
                content=chunk_str,
                embedding=vec,
            )
        )

    await db.flush()
    if commit:
        await db.commit()
    return doc


async def reindex_all_documents(
    db: AsyncSession,
    *,
    force: bool = False,
    embedding_provider: EmbeddingProvider | None = None,
    commit: bool = False,
) -> int:
    """Ensure all active `KBDocument` records have indexed chunks and embeddings."""
    provider = embedding_provider or get_embedding_provider()
    result = await db.execute(select(KBDocument).where(KBDocument.active.is_(True)))
    docs = list(result.scalars().all())
    reindexed = 0

    for doc in docs:
        if not force:
            existing = await db.execute(
                select(KBChunk.id).where(KBChunk.document_id == doc.id).limit(1)
            )
            if existing.first() is not None:
                continue

        await db.execute(delete(KBChunk).where(KBChunk.document_id == doc.id))
        raw_chunks = chunk_text(doc.body) or [doc.title]
        indexed_texts = [f"{doc.title}\n{c}" if doc.title not in c else c for c in raw_chunks]
        vectors = provider.embed_texts(indexed_texts, is_query=False)

        for idx, (chunk_str, vec) in enumerate(zip(raw_chunks, vectors)):
            db.add(
                KBChunk(
                    document_id=doc.id,
                    chunk_index=idx,
                    content=chunk_str,
                    embedding=vec,
                )
            )
        reindexed += 1

    await db.flush()
    if commit:
        await db.commit()
    return reindexed
