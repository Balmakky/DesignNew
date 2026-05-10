"""Embedding providers for the retrieval stack.

The design keeps a stable `embed_text` / `embed_batch` / `cosine_similarity` API
so callers (ingestion, retrieval) don't care where vectors came from. A real
provider (OpenAI) is used when `settings.embedding_provider == "openai"` and a
valid key is present; otherwise we fall back to a deterministic BLAKE2b hash
provider so tests and offline dev keep working.

Both providers expose the same `dimensions` so stored vectors remain
comparable within a single deployment. If you switch providers or dimensions,
run the re-embed backfill before relying on vector search again.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from abc import ABC, abstractmethod
from functools import lru_cache
from typing import Iterable, Sequence

from app.core.config import settings

logger = logging.getLogger(__name__)

TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]+")

# Domain-specific token expansions used by the deterministic fallback. These
# let the hashed embedding partially survive synonym mismatch (egress ↔ exit,
# sprinkler ↔ suppression, …) without a real model.
EXPANSIONS = {
    "egress": ["exit", "exit_access", "travel_distance", "evacuation"],
    "exit": ["egress", "exit_access", "exit_discharge"],
    "sprinkler": ["fire_protection", "active_fire_protection", "suppression"],
    "fire": ["life_safety", "fire_protection", "smoke", "flame"],
    "occupancy": ["use", "classification", "building_use"],
    "rating": ["fire_resistance", "separation", "rated"],
    "ventilation": ["mechanical", "air", "smoke_control"],
    "accessibility": ["accessible", "route", "ramp"],
    "structural": ["load", "seismic", "foundation"],
}


def tokenize(text: str) -> list[str]:
    tokens = [token.lower() for token in TOKEN_RE.findall(text or "")]
    expanded: list[str] = []
    for token in tokens:
        expanded.append(token)
        expanded.extend(EXPANSIONS.get(token, []))
    return expanded


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    # Vectors are L2-normalized on write, so dot product == cosine similarity.
    return sum(a * b for a, b in zip(left, right))


class EmbeddingProvider(ABC):
    @property
    @abstractmethod
    def dimensions(self) -> int: ...

    @property
    @abstractmethod
    def label(self) -> str: ...

    @property
    def is_real(self) -> bool:
        """True if the provider makes a network call to a real embedding model."""
        return False

    @abstractmethod
    def embed(self, text: str) -> list[float]: ...

    def embed_batch(self, texts: Iterable[str]) -> list[list[float]]:
        return [self.embed(text) for text in texts]


class HashedEmbeddingProvider(EmbeddingProvider):
    """Deterministic BLAKE2b hash provider. No network. Used as fallback."""

    def __init__(self, dimensions: int = 384) -> None:
        self._dimensions = dimensions

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @property
    def label(self) -> str:
        return f"hashed:{self._dimensions}"

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self._dimensions
        for token in tokenize(text):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "big") % self._dimensions
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[bucket] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0:
            return vector
        return [value / norm for value in vector]


class OpenAIEmbeddingProvider(EmbeddingProvider):
    """Real embedding provider using OpenAI's /v1/embeddings endpoint.

    Batches text via OpenAI's built-in batching and falls back to the hashed
    provider on any error so a transient API failure never bricks ingestion.
    """

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        dimensions: int,
        batch_size: int = 64,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._dimensions = dimensions
        self._batch_size = max(1, batch_size)
        self._fallback = HashedEmbeddingProvider(dimensions=dimensions)
        self._client = None

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @property
    def label(self) -> str:
        return f"openai:{self._model}:{self._dimensions}" if self._api_key else "openai:missing-key"

    @property
    def is_real(self) -> bool:
        return bool(self._api_key)

    def _lazy_client(self):
        if self._client is not None:
            return self._client
        try:
            from openai import OpenAI

            self._client = OpenAI(api_key=self._api_key, base_url=self._base_url)
        except ImportError:
            logger.warning("openai package not installed; using hashed fallback")
            self._client = None
        return self._client

    def embed(self, text: str) -> list[float]:
        return self.embed_batch([text])[0]

    def embed_batch(self, texts: Iterable[str]) -> list[list[float]]:
        texts_list = [t or "" for t in texts]
        if not texts_list:
            return []
        if not self._api_key:
            return self._fallback.embed_batch(texts_list)

        client = self._lazy_client()
        if client is None:
            return self._fallback.embed_batch(texts_list)

        results: list[list[float]] = []
        for start in range(0, len(texts_list), self._batch_size):
            batch = texts_list[start : start + self._batch_size]
            try:
                response = client.embeddings.create(
                    model=self._model,
                    input=batch,
                    dimensions=self._dimensions,
                )
                batch_vectors = [self._normalize(item.embedding) for item in response.data]
            except Exception:
                logger.exception(
                    "OpenAI embedding call failed (model=%s, batch=%d); falling back to hashed",
                    self._model,
                    len(batch),
                )
                batch_vectors = self._fallback.embed_batch(batch)
            results.extend(batch_vectors)
        return results

    @staticmethod
    def _normalize(vector: Sequence[float]) -> list[float]:
        values = [float(v) for v in vector]
        norm = math.sqrt(sum(v * v for v in values))
        if norm == 0:
            return values
        return [v / norm for v in values]


@lru_cache(maxsize=1)
def get_embedding_provider() -> EmbeddingProvider:
    provider = (settings.embedding_provider or "hashed").lower()
    if provider in {"openai", "openai-compatible", "azure-openai"} and settings.openai_api_key:
        return OpenAIEmbeddingProvider(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            model=settings.openai_embedding_model,
            dimensions=settings.openai_embedding_dimensions,
            batch_size=settings.embedding_batch_size,
        )
    if provider in {"openai", "openai-compatible", "azure-openai"}:
        logger.warning(
            "embedding_provider=%s but OPENAI_API_KEY is empty; falling back to hashed embeddings",
            provider,
        )
    return HashedEmbeddingProvider(dimensions=settings.openai_embedding_dimensions)


def reset_embedding_provider_cache() -> None:
    """Allow tests to pick up settings changes made after module import."""
    get_embedding_provider.cache_clear()


# Backwards-compatible module-level helpers used throughout the codebase.
def embed_text(text: str) -> list[float]:
    return get_embedding_provider().embed(text)


def embed_batch(texts: Iterable[str]) -> list[list[float]]:
    return get_embedding_provider().embed_batch(texts)
