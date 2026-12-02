"""Knowledge base package: local zero-cost embeddings, hybrid search, and ingestion."""

from app.knowledge.embeddings import (
    DEFAULT_EMBEDDING_MODEL,
    EMBEDDING_DIM,
    EmbeddingProvider,
    cosine_similarity,
    embed_text,
    embed_texts,
    get_embedding_provider,
)
from app.knowledge.ingest import chunk_text, ingest_document, reindex_all_documents
from app.knowledge.search import estimate_tokens, get_small_faq_text, search_knowledge

__all__ = [
    "DEFAULT_EMBEDDING_MODEL",
    "EMBEDDING_DIM",
    "EmbeddingProvider",
    "chunk_text",
    "cosine_similarity",
    "embed_text",
    "embed_texts",
    "estimate_tokens",
    "get_embedding_provider",
    "get_small_faq_text",
    "ingest_document",
    "reindex_all_documents",
    "search_knowledge",
]
