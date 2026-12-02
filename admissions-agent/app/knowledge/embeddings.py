"""Zero-cost local multilingual embeddings with deterministic fast fallback.

Uses `intfloat/multilingual-e5-small` (384 dims) via `sentence-transformers` when
installed and locally cached, and falls back cleanly to a deterministic
384-dimensional multilingual word + character n-gram hashed embedding so unit tests
and offline environments run fast with zero network downloads or API costs.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from typing import Sequence

EMBEDDING_DIM = 384
DEFAULT_EMBEDDING_MODEL = "intfloat/multilingual-e5-small"

_TOKEN_RE = re.compile(r"[\w\u0600-\u06FF]+", re.UNICODE)


def _deterministic_embed(text: str, dim: int = EMBEDDING_DIM) -> list[float]:
    """Compute a deterministic L2-normalized 384-dim multilingual n-gram embedding.

    Combines word unigrams/bigrams and character 3-grams (works across English,
    Roman Urdu spelling variants, and Urdu Arabic script).
    """
    vec = [0.0] * dim
    normalized = " ".join(text.lower().strip().split())
    if not normalized:
        return vec

    tokens = _TOKEN_RE.findall(normalized)
    features: list[tuple[str, float]] = []

    for tok in tokens:
        features.append((f"w:{tok}", 2.0))
        padded = f"<{tok}>"
        if len(padded) >= 3:
            for i in range(len(padded) - 2):
                features.append((f"c:{padded[i : i + 3]}", 1.0))

    for i in range(len(tokens) - 1):
        features.append((f"b:{tokens[i]}_{tokens[i + 1]}", 1.5))

    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest[:4], "little")
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        idx = h % dim
        vec[idx] += sign * weight

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        inv = 1.0 / norm
        vec = [round(v * inv, 6) for v in vec]
    return vec


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute cosine similarity between two equal-length vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


class EmbeddingProvider:
    """Zero-cost local embedding provider (384-dim)."""

    def __init__(
        self,
        model_name: str | None = None,
        dim: int = EMBEDDING_DIM,
        use_sentence_transformers: bool | None = None,
    ) -> None:
        self.model_name = model_name or os.getenv("EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL)
        self.dim = dim
        self._st_model = None
        self._st_attempted = False

        if use_sentence_transformers is None:
            env_flag = os.getenv("EMBEDDING_BACKEND", "").lower()
            if env_flag in ("local", "hash", "fallback", "mock") or self.model_name in (
                "local-hash",
                "fallback",
                "mock",
            ):
                self._allow_st = False
            else:
                self._allow_st = True
        else:
            self._allow_st = use_sentence_transformers

    def _load_st_model(self):
        if self._st_attempted:
            return self._st_model
        self._st_attempted = True
        if not self._allow_st:
            return None
        try:
            from sentence_transformers import SentenceTransformer  # type: ignore

            allow_download = os.getenv("EMBEDDING_ALLOW_DOWNLOAD", "false").lower() == "true"
            self._st_model = SentenceTransformer(
                self.model_name,
                local_files_only=not allow_download,
            )
        except Exception:
            self._st_model = None
        return self._st_model

    @property
    def backend_name(self) -> str:
        """Return active embedding backend identifier."""
        return "sentence-transformers" if self._load_st_model() is not None else "local-ngram-hash"

    def embed_texts(
        self, texts: Sequence[str], *, is_query: bool = False
    ) -> list[list[float]]:
        """Embed a batch of texts into 384-dim float vectors."""
        if not texts:
            return []

        model = self._load_st_model()
        if model is not None:
            prefix = "query: " if is_query else "passage: "
            prefixed = [f"{prefix}{t}" if "e5" in self.model_name.lower() else t for t in texts]
            vectors = model.encode(prefixed, normalize_embeddings=True)
            return [[float(x) for x in row] for row in vectors]

        return [_deterministic_embed(t, dim=self.dim) for t in texts]

    def embed_text(self, text: str, *, is_query: bool = False) -> list[float]:
        """Embed a single text into a 384-dim float vector."""
        return self.embed_texts([text], is_query=is_query)[0]


_default_provider: EmbeddingProvider | None = None


def get_embedding_provider() -> EmbeddingProvider:
    """Return process-wide singleton EmbeddingProvider."""
    global _default_provider
    if _default_provider is None:
        _default_provider = EmbeddingProvider()
    return _default_provider


def embed_text(text: str, *, is_query: bool = False) -> list[float]:
    """Convenience wrapper around the default EmbeddingProvider."""
    return get_embedding_provider().embed_text(text, is_query=is_query)


def embed_texts(texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]:
    """Convenience batch wrapper around the default EmbeddingProvider."""
    return get_embedding_provider().embed_texts(texts, is_query=is_query)
