"""Rerankers for retrieval results.

A reranker takes the top-K candidates produced by hybrid (lexical + vector)
retrieval and re-scores them with a stronger model that sees more context.
For the MVP we ship:

  * `PassthroughReranker` — identity, zero cost, used by default.
  * `LLMReranker`        — asks the configured LLM to score each candidate's
                           relevance to the query on a 0-1 scale and reorders
                           accordingly. Safe-by-default: a failure or missing
                           LLM just returns the original ordering.

The contract is deliberately narrow so a Cohere / Voyage rerank endpoint can
be dropped in later without changing callers.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Sequence

from app.core.config import settings
from app.schemas import SearchResult
from app.services.llm import LLMProvider, get_llm_provider

logger = logging.getLogger(__name__)


class Reranker(ABC):
    @property
    @abstractmethod
    def label(self) -> str: ...

    @abstractmethod
    def rerank(self, query: str, candidates: Sequence[SearchResult], top_k: int) -> list[SearchResult]: ...


class PassthroughReranker(Reranker):
    @property
    def label(self) -> str:
        return "passthrough"

    def rerank(self, query: str, candidates: Sequence[SearchResult], top_k: int) -> list[SearchResult]:
        return list(candidates)[:top_k]


class LLMReranker(Reranker):
    """Score candidates with the configured LLM.

    Scoring prompt is intentionally deterministic and schema-constrained. If
    the LLM is disabled, errors, or returns malformed output, we fall back to
    the original ordering so retrieval never regresses below the hybrid score.
    """

    def __init__(self, llm: LLMProvider | None = None) -> None:
        self.llm = llm or get_llm_provider()

    @property
    def label(self) -> str:
        return f"llm:{self.llm.label}" if self.llm.is_enabled else "llm:disabled"

    def rerank(self, query: str, candidates: Sequence[SearchResult], top_k: int) -> list[SearchResult]:
        if not candidates:
            return []
        if not self.llm.is_enabled or len(candidates) <= 1:
            return list(candidates)[:top_k]

        snippets = []
        for idx, candidate in enumerate(candidates):
            snippets.append(
                f"[{idx}] title={candidate.title!r} | snippet={candidate.snippet[:600]!r}"
            )
        payload = self.llm.complete_json(
            system=(
                "You rerank regulation retrieval candidates for a construction compliance "
                "review. Score each candidate's relevance to the query on a 0.0-1.0 scale. "
                "Return JSON only with shape {\"scores\": [{\"index\": int, \"score\": float}, ...]}. "
                "Do not invent indices. Do not explain."
            ),
            user=(
                f"Query: {query}\n\nCandidates:\n" + "\n".join(snippets) +
                f"\n\nReturn scores for every candidate index from 0 to {len(candidates) - 1}."
            ),
            temperature=0.0,
        )
        scores = payload.get("scores") if isinstance(payload, dict) else None
        if not isinstance(scores, list):
            return list(candidates)[:top_k]

        score_by_index: dict[int, float] = {}
        for item in scores:
            if not isinstance(item, dict):
                continue
            try:
                idx = int(item.get("index"))
                score = float(item.get("score"))
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(candidates):
                score_by_index[idx] = max(0.0, min(score, 1.0))

        if not score_by_index:
            return list(candidates)[:top_k]

        # Fold the LLM score in as a large additive term on top of the fused
        # score so strong reranker signal dominates but we still keep some
        # lexical/vector ordering for ties.
        ordered = sorted(
            enumerate(candidates),
            key=lambda pair: (score_by_index.get(pair[0], 0.0) * 10.0) + pair[1].score,
            reverse=True,
        )
        return [candidate for _, candidate in ordered[:top_k]]


def get_reranker() -> Reranker:
    if settings.reranker_enabled:
        return LLMReranker()
    return PassthroughReranker()
