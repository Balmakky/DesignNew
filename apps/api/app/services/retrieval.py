"""Hybrid retrieval over the regulation knowledge base.

This module is the production substitute for the earlier keyword-only
retriever. It supports two execution paths that both return the same
`SearchResult` shape so callers (review engine, chat, evidence lookup) don't
change:

  * Postgres / pgvector path
        - BM25-style lexical: `ts_rank_cd(lexical_tsv, plainto_tsquery(q))`
          backed by a GIN index over a generated tsvector column.
        - Vector similarity: `1 - (embedding <=> :qvec)` (cosine) backed by
          an IVFFLAT index over a pgvector column.
        - The two candidate lists are fused with Reciprocal Rank Fusion.
        - An optional reranker re-scores the fused top-K.

  * Portable Python path (used on SQLite and whenever vector/tsvector
    columns haven't been backfilled)
        - Lexical TF-ish score against chunk text.
        - Cosine similarity against the embedding stored in `metadata_json`.
        - Combined with the configured lexical/vector weights.

`search_submission_evidence` stays in pure Python — a submission's file
count is small and often has only filenames to match on.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from typing import Any, Iterable

from sqlalchemy import select, text as sa_text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import (
    KbChunk,
    KbDocument,
    KbDocumentVersion,
    KbFolder,
    KbRequirement,
    Submission,
    SubmissionFile,
)
from app.schemas import SearchResult
from app.services.embeddings import (
    EmbeddingProvider,
    cosine_similarity,
    get_embedding_provider,
)
from app.services.reranker import PassthroughReranker, Reranker, get_reranker

logger = logging.getLogger(__name__)

TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]+")


# ---------------------------------------------------------------------------
# Acronym / glossary expansion
# ---------------------------------------------------------------------------
# Code text is dense with acronyms (FRR, NL, ASCE, HVAC, MEP, …). A reviewer
# typing "FRR for shafts" should also retrieve chunks that spell out "fire
# resistance rating" — which most code prose does. Without expansion, the
# query-side BM25 misses those chunks entirely; the dense vector partially
# compensates but not reliably.
#
# The expansions below are conservative: domain acronyms used in IBC, SBC,
# ASCE, ASHRAE, NFPA, IECC, IEC 60364, and the Saudi MOI fire code chapters
# the platform is most likely to ingest. Keep entries lower-case keys; the
# match is case-insensitive on whole-token boundaries.
ACRONYM_GLOSSARY: dict[str, list[str]] = {
    # Fire-life-safety
    "frr": ["fire", "resistance", "rating"],
    "fr": ["fire", "resistance"],
    "nl": ["no", "limit", "not", "limited"],
    "ns": ["non", "sprinklered"],
    "s": ["sprinklered"],
    "fa": ["fire", "alarm"],
    "fp": ["fire", "protection"],
    "ahj": ["authority", "having", "jurisdiction"],
    # Structural
    "asce": ["american", "society", "of", "civil", "engineers"],
    "lrfd": ["load", "resistance", "factor", "design"],
    "asd": ["allowable", "stress", "design"],
    "sds": ["design", "spectral", "response", "acceleration"],
    "sd1": ["design", "spectral", "response", "acceleration"],
    # Mechanical
    "hvac": ["heating", "ventilation", "air", "conditioning"],
    "ahu": ["air", "handling", "unit"],
    "vav": ["variable", "air", "volume"],
    "rtu": ["rooftop", "unit"],
    "btu": ["british", "thermal", "unit"],
    "cfm": ["cubic", "feet", "per", "minute"],
    "lps": ["liters", "per", "second"],
    "iaq": ["indoor", "air", "quality"],
    # Electrical
    "lpd": ["lighting", "power", "density"],
    "ocpd": ["overcurrent", "protective", "device"],
    "gfci": ["ground", "fault", "circuit", "interrupter"],
    "afci": ["arc", "fault", "circuit", "interrupter"],
    "sccr": ["short", "circuit", "current", "rating"],
    # Codes
    "ibc": ["international", "building", "code"],
    "sbc": ["saudi", "building", "code"],
    "iecc": ["international", "energy", "conservation", "code"],
    "iec": ["international", "electrotechnical", "commission"],
    "nfpa": ["national", "fire", "protection", "association"],
    "ada": ["accessible", "accessibility"],
    "mep": ["mechanical", "electrical", "plumbing"],
    "boh": ["back", "of", "house"],
    "foh": ["front", "of", "house"],
    "occ": ["occupancy"],
    "occ.": ["occupancy"],
}


def _expand_acronyms(terms: list[str]) -> list[str]:
    """Return the original terms plus any glossary expansions, deduped."""
    expanded: list[str] = list(terms)
    seen = set(terms)
    for term in terms:
        for synonym in ACRONYM_GLOSSARY.get(term, []):
            if synonym not in seen:
                expanded.append(synonym)
                seen.add(synonym)
    return expanded


def tokenize(text_value: str) -> list[str]:
    base = [token.lower() for token in TOKEN_RE.findall(text_value or "")]
    return _expand_acronyms(base)


def snippet(text_value: str, terms: list[str], limit: int = 360) -> str:
    if not text_value:
        return ""
    lower = text_value.lower()
    positions = [lower.find(term) for term in terms if lower.find(term) >= 0]
    start = max(min(positions) - 80, 0) if positions else 0
    return text_value[start : start + limit].strip()


@dataclass(frozen=True)
class RetrievalQuery:
    query: str
    folder_ids: list[str] | None = None
    discipline_tags: list[str] | None = None
    limit: int = 8
    include_requirements: bool = True


def _format_vector_literal(vector: list[float]) -> str:
    """pgvector accepts vectors as '[v1,v2,...]' text literals."""
    return "[" + ",".join(f"{v:.6f}" for v in vector) + "]"


def _reciprocal_rank_fusion(
    rankings: Iterable[list[str]], k: int = 60
) -> dict[str, float]:
    """Classic RRF: score(d) = sum_r 1 / (k + rank_r(d))."""
    fused: dict[str, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking):
            fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (k + rank + 1)
    return fused


class HybridRetriever:
    """Hybrid retrieval facade: BM25 + vector + RRF + optional rerank.

    Dialect-aware: uses pgvector/tsvector on Postgres and falls back to a
    pure-Python scoring loop on SQLite or when index columns aren't populated.
    """

    def __init__(
        self,
        embedder: EmbeddingProvider | None = None,
        reranker: Reranker | None = None,
    ) -> None:
        self.embedder = embedder or get_embedding_provider()
        self.reranker = reranker or PassthroughReranker()

    # ------------------------------------------------------------------
    # Public surface
    # ------------------------------------------------------------------

    def search_kb(self, db: Session, query: RetrievalQuery) -> list[SearchResult]:
        terms = tokenize(query.query)
        if not terms and not query.query.strip():
            return []

        candidates: list[SearchResult]
        if self._postgres_vector_available(db):
            try:
                candidates = self._search_kb_postgres(db, query, terms)
            except Exception:
                logger.exception("Postgres hybrid path failed; falling back to Python retriever")
                candidates = self._search_kb_python(db, query, terms)
        else:
            candidates = self._search_kb_python(db, query, terms)

        if not candidates:
            return []

        reranked = self.reranker.rerank(query.query, candidates, top_k=max(query.limit, 1))
        return reranked[: query.limit]

    def search_submission_evidence(
        self, db: Session, submission: Submission, query: str, limit: int = 6
    ) -> list[SearchResult]:
        terms = tokenize(query)
        results: list[SearchResult] = []
        query_vector = self.embedder.embed(query) if terms else None
        for file in submission.files:
            body = file.extracted_text or ""
            lexical = self._score(body, terms)
            if lexical <= 0 and terms:
                # Drawings with sparse OCR: filename can still be useful evidence.
                lexical = self._score(file.filename, terms) * 0.4
            vector_score = 0.0
            if query_vector:
                file_embedding = (file.metadata_json or {}).get("embedding")
                if isinstance(file_embedding, list) and file_embedding:
                    vector_score = cosine_similarity(
                        query_vector, [float(v) for v in file_embedding]
                    )
            combined = (
                settings.retriever_lexical_weight * lexical
                + settings.retriever_vector_weight * max(vector_score, 0.0)
            )
            if combined <= 0:
                continue
            results.append(
                SearchResult(
                    source_type="submission_file",
                    source_id=file.id,
                    title=file.filename,
                    score=combined,
                    snippet=snippet(body or file.filename, terms),
                    metadata={
                        "role": file.role.value,
                        "page_count": file.page_count,
                        "content_type": file.content_type,
                        "sheet_id": file.sheet_id,
                    },
                )
            )
        return sorted(results, key=lambda item: item.score, reverse=True)[:limit]

    # ------------------------------------------------------------------
    # Postgres path (pgvector + tsvector + RRF)
    # ------------------------------------------------------------------

    def _postgres_vector_available(self, db: Session) -> bool:
        bind = db.get_bind()
        if bind is None or bind.dialect.name != "postgresql":
            return False
        try:
            exists = db.execute(
                sa_text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'kb_chunks' AND column_name = 'embedding' LIMIT 1"
                )
            ).first()
            return exists is not None
        except Exception:
            logger.exception("Failed to probe kb_chunks.embedding; falling back to Python retriever")
            return False

    def _search_kb_postgres(
        self, db: Session, query: RetrievalQuery, terms: list[str]
    ) -> list[SearchResult]:
        candidate_limit = max(settings.retriever_candidate_limit, query.limit * 2)
        query_vec = _format_vector_literal(self.embedder.embed(query.query))

        # Pass the acronym-expanded query to plainto_tsquery so postgres
        # BM25 matches synonyms too (e.g. "FRR" → also matches chunks
        # spelling out "fire resistance rating"). Falls back to the raw
        # query if expansion produced no terms.
        expanded_query = " ".join(terms) if terms else query.query

        folder_filter_sql = ""
        bind_params: dict[str, Any] = {"qvec": query_vec, "limit": candidate_limit}
        if query.folder_ids:
            folder_filter_sql = "AND doc.folder_id = ANY(:folder_ids)"
            bind_params["folder_ids"] = list(query.folder_ids)

        # ---- Chunks: BM25 lexical ------------------------------------------------
        chunk_lexical_rows: list[Any] = []
        if terms:
            chunk_lexical_rows = list(
                db.execute(
                    sa_text(
                        f"""
                        SELECT chunk.id AS chunk_id,
                               chunk.text AS chunk_text,
                               chunk.page_number,
                               chunk.section_number,
                               chunk.section_title,
                               chunk.discipline_tags,
                               doc.id AS document_id,
                               doc.title AS document_title,
                               folder.id AS folder_id,
                               folder.name AS folder_name,
                               ver.id AS version_id,
                               ver.version_label,
                               ts_rank_cd(chunk.lexical_tsv, plainto_tsquery('english', :q)) AS lex_score
                        FROM kb_chunks chunk
                        JOIN kb_document_versions ver ON chunk.document_version_id = ver.id
                        JOIN kb_documents doc ON ver.document_id = doc.id
                        JOIN kb_folders folder ON doc.folder_id = folder.id
                        WHERE chunk.lexical_tsv @@ plainto_tsquery('english', :q)
                          {folder_filter_sql}
                        ORDER BY lex_score DESC
                        LIMIT :limit
                        """
                    ),
                    {**bind_params, "q": expanded_query},
                ).mappings()
            )

        # ---- Chunks: vector cosine ---------------------------------------------
        chunk_vector_rows = list(
            db.execute(
                sa_text(
                    f"""
                    SELECT chunk.id AS chunk_id,
                           chunk.text AS chunk_text,
                           chunk.page_number,
                           chunk.section_number,
                           chunk.section_title,
                           chunk.discipline_tags,
                           doc.id AS document_id,
                           doc.title AS document_title,
                           folder.id AS folder_id,
                           folder.name AS folder_name,
                           ver.id AS version_id,
                           ver.version_label,
                           (1 - (chunk.embedding <=> CAST(:qvec AS vector))) AS vec_score
                    FROM kb_chunks chunk
                    JOIN kb_document_versions ver ON chunk.document_version_id = ver.id
                    JOIN kb_documents doc ON ver.document_id = doc.id
                    JOIN kb_folders folder ON doc.folder_id = folder.id
                    WHERE chunk.embedding IS NOT NULL
                      {folder_filter_sql}
                    ORDER BY chunk.embedding <=> CAST(:qvec AS vector)
                    LIMIT :limit
                    """
                ),
                bind_params,
            ).mappings()
        )

        chunk_results = self._fuse_chunk_rows(
            chunk_lexical_rows, chunk_vector_rows, terms, query.discipline_tags
        )

        # ---- Requirements: BM25 + vector --------------------------------------
        req_results: list[SearchResult] = []
        if query.include_requirements:
            req_lexical_rows: list[Any] = []
            if terms:
                req_lexical_rows = list(
                    db.execute(
                        sa_text(
                            f"""
                            SELECT req.id AS req_id,
                                   req.requirement_key,
                                   req.summary,
                                   req.normative_text,
                                   req.discipline_tags,
                                   req.chunk_id,
                                   doc.id AS document_id,
                                   doc.title AS document_title,
                                   folder.id AS folder_id,
                                   folder.name AS folder_name,
                                   ver.id AS version_id,
                                   ver.version_label,
                                   chunk.page_number,
                                   chunk.section_number,
                                   chunk.section_title,
                                   ts_rank_cd(req.lexical_tsv, plainto_tsquery('english', :q)) AS lex_score
                            FROM kb_requirements req
                            JOIN kb_document_versions ver ON req.document_version_id = ver.id
                            JOIN kb_documents doc ON ver.document_id = doc.id
                            JOIN kb_folders folder ON doc.folder_id = folder.id
                            LEFT JOIN kb_chunks chunk ON req.chunk_id = chunk.id
                            WHERE req.lexical_tsv @@ plainto_tsquery('english', :q)
                              {folder_filter_sql}
                            ORDER BY lex_score DESC
                            LIMIT :limit
                            """
                        ),
                        {**bind_params, "q": expanded_query},
                    ).mappings()
                )

            req_vector_rows = list(
                db.execute(
                    sa_text(
                        f"""
                        SELECT req.id AS req_id,
                               req.requirement_key,
                               req.summary,
                               req.normative_text,
                               req.discipline_tags,
                               req.chunk_id,
                               doc.id AS document_id,
                               doc.title AS document_title,
                               folder.id AS folder_id,
                               folder.name AS folder_name,
                               ver.id AS version_id,
                               ver.version_label,
                               chunk.page_number,
                               chunk.section_number,
                               chunk.section_title,
                               (1 - (req.embedding <=> CAST(:qvec AS vector))) AS vec_score
                        FROM kb_requirements req
                        JOIN kb_document_versions ver ON req.document_version_id = ver.id
                        JOIN kb_documents doc ON ver.document_id = doc.id
                        JOIN kb_folders folder ON doc.folder_id = folder.id
                        LEFT JOIN kb_chunks chunk ON req.chunk_id = chunk.id
                        WHERE req.embedding IS NOT NULL
                          {folder_filter_sql}
                        ORDER BY req.embedding <=> CAST(:qvec AS vector)
                        LIMIT :limit
                        """
                    ),
                    bind_params,
                ).mappings()
            )

            req_results = self._fuse_requirement_rows(
                req_lexical_rows, req_vector_rows, terms, query.discipline_tags
            )

        merged = chunk_results + req_results
        return sorted(merged, key=lambda item: item.score, reverse=True)[
            : max(candidate_limit, query.limit)
        ]

    def _fuse_chunk_rows(
        self,
        lexical_rows: list[Any],
        vector_rows: list[Any],
        terms: list[str],
        discipline_tags: list[str] | None,
    ) -> list[SearchResult]:
        lexical_ids = [row["chunk_id"] for row in lexical_rows]
        vector_ids = [row["chunk_id"] for row in vector_rows]
        rrf_scores = _reciprocal_rank_fusion(
            [lexical_ids, vector_ids], k=settings.retriever_rrf_k
        )

        # Capture each row's actual vec_score (cosine similarity) so the
        # final score reflects semantic strength, not just rank position.
        # RRF alone can't tell a 0.75 cosine match from a 0.51 — both
        # are rank 0. Mixing the raw vec_score in puts strong matches
        # ahead of weak ones, even when both are rank 0 in their
        # respective rankings.
        vec_score_by_id: dict[str, float] = {
            row["chunk_id"]: float(row.get("vec_score") or 0.0)
            for row in vector_rows
        }
        lex_score_by_id: dict[str, float] = {
            row["chunk_id"]: float(row.get("lex_score") or 0.0)
            for row in lexical_rows
        }

        row_by_id: dict[str, Any] = {}
        for row in lexical_rows + vector_rows:
            row_by_id.setdefault(row["chunk_id"], row)

        requested = {d.lower() for d in (discipline_tags or [])}
        results: list[SearchResult] = []
        for chunk_id, rrf in rrf_scores.items():
            row = row_by_id[chunk_id]
            disc_boost = self._discipline_boost(requested, row.get("discipline_tags"))
            section_boost = 0.05 if row.get("section_number") else 0.0
            vec_score = vec_score_by_id.get(chunk_id, 0.0)
            lex_score = lex_score_by_id.get(chunk_id, 0.0)
            # Final score blends:
            #   * RRF (rank fusion across both signals)
            #   * vec_score itself, scaled so a 0.75 cosine adds ~0.45
            #   * a small lex_score nudge for keyword-density wins
            #   * structural boosts (discipline, section_number)
            # Without the vec_score term, RRF alone tops out at ~0.033
            # so the boosts dominate and rankings collapse to flat ties.
            score = (
                rrf
                + 0.6 * vec_score
                + 0.15 * lex_score
                + disc_boost
                + section_boost
            )
            results.append(
                SearchResult(
                    source_type="kb_chunk",
                    source_id=chunk_id,
                    title=row["document_title"],
                    score=score,
                    snippet=snippet(row["chunk_text"] or "", terms),
                    metadata={
                        "document_id": row["document_id"],
                        "folder_id": row["folder_id"],
                        "folder_name": row["folder_name"],
                        "version_id": row["version_id"],
                        "version": row["version_label"],
                        "page_number": row.get("page_number"),
                        "section_number": row.get("section_number"),
                        "section_title": row.get("section_title"),
                        "chunk_id": chunk_id,
                        "vec_score": vec_score,
                        "lex_score": lex_score,
                    },
                )
            )
        return results

    def _fuse_requirement_rows(
        self,
        lexical_rows: list[Any],
        vector_rows: list[Any],
        terms: list[str],
        discipline_tags: list[str] | None,
    ) -> list[SearchResult]:
        lexical_ids = [row["req_id"] for row in lexical_rows]
        vector_ids = [row["req_id"] for row in vector_rows]
        rrf_scores = _reciprocal_rank_fusion(
            [lexical_ids, vector_ids], k=settings.retriever_rrf_k
        )

        vec_score_by_id: dict[str, float] = {
            row["req_id"]: float(row.get("vec_score") or 0.0)
            for row in vector_rows
        }
        lex_score_by_id: dict[str, float] = {
            row["req_id"]: float(row.get("lex_score") or 0.0)
            for row in lexical_rows
        }

        row_by_id: dict[str, Any] = {}
        for row in lexical_rows + vector_rows:
            row_by_id.setdefault(row["req_id"], row)

        requested = {d.lower() for d in (discipline_tags or [])}
        results: list[SearchResult] = []
        for req_id, rrf in rrf_scores.items():
            row = row_by_id[req_id]
            disc_boost = self._discipline_boost(requested, row.get("discipline_tags"))
            # Tiny tie-breaker only — chunks and requirements should
            # compete on actual signal strength, not on layer type.
            # A bad requirement shouldn't out-score a perfect chunk
            # just because it was extracted by the LLM. The 0.02 boost
            # only matters when chunks and requirements tie on raw
            # signal, which gives the cleaner, deduped requirement
            # the edge. (Old value was 0.08, which made garbage
            # requirements out-rank canonical chunks.)
            req_boost = 0.02
            vec_score = vec_score_by_id.get(req_id, 0.0)
            lex_score = lex_score_by_id.get(req_id, 0.0)
            haystack = f"{row['summary']}\n{row['normative_text']}"
            results.append(
                SearchResult(
                    source_type="kb_requirement",
                    source_id=req_id,
                    title=row["document_title"],
                    score=(
                        rrf
                        + 0.6 * vec_score
                        + 0.15 * lex_score
                        + disc_boost
                        + req_boost
                    ),
                    snippet=snippet(haystack, terms),
                    metadata={
                        "document_id": row["document_id"],
                        "folder_id": row["folder_id"],
                        "folder_name": row["folder_name"],
                        "version_id": row["version_id"],
                        "version": row["version_label"],
                        "chunk_id": row.get("chunk_id"),
                        "requirement_key": row["requirement_key"],
                        "page_number": row.get("page_number"),
                        "section_number": row.get("section_number"),
                        "section_title": row.get("section_title"),
                    },
                )
            )
        return results

    # ------------------------------------------------------------------
    # Portable Python path (SQLite / un-backfilled KB)
    # ------------------------------------------------------------------

    def _search_kb_python(
        self, db: Session, query: RetrievalQuery, terms: list[str]
    ) -> list[SearchResult]:
        if not terms:
            return []
        query_vector = self.embedder.embed(query.query)
        discipline_filter = {d.lower() for d in (query.discipline_tags or [])}

        chunk_stmt = (
            select(KbChunk, KbDocument, KbDocumentVersion, KbFolder)
            .join(KbDocumentVersion, KbChunk.document_version_id == KbDocumentVersion.id)
            .join(KbDocument, KbDocumentVersion.document_id == KbDocument.id)
            .join(KbFolder, KbDocument.folder_id == KbFolder.id)
        )
        if query.folder_ids:
            chunk_stmt = chunk_stmt.where(KbDocument.folder_id.in_(query.folder_ids))

        results: list[SearchResult] = []
        for chunk, doc, version, folder in db.execute(chunk_stmt).all():
            lexical_score = self._score(chunk.text, terms)
            vector_score = self._vector_score(query_vector, chunk.metadata_json, chunk.text)
            discipline_boost = self._discipline_boost(discipline_filter, chunk.discipline_tags)
            if lexical_score <= 0 and vector_score < 0.08:
                continue
            score = (
                settings.retriever_lexical_weight * lexical_score
                + settings.retriever_vector_weight * vector_score
                + discipline_boost
                + (0.2 if chunk.section_number else 0.0)
            )
            results.append(
                SearchResult(
                    source_type="kb_chunk",
                    source_id=chunk.id,
                    title=doc.title,
                    score=score,
                    snippet=snippet(chunk.text, terms),
                    metadata={
                        "document_id": doc.id,
                        "folder_id": folder.id,
                        "folder_name": folder.name,
                        "version_id": version.id,
                        "version": version.version_label,
                        "page_number": chunk.page_number,
                        "section_number": chunk.section_number,
                        "section_title": chunk.section_title,
                        "chunk_id": chunk.id,
                    },
                )
            )

        if query.include_requirements:
            req_stmt = (
                select(KbRequirement, KbDocument, KbDocumentVersion, KbFolder, KbChunk)
                .join(KbDocumentVersion, KbRequirement.document_version_id == KbDocumentVersion.id)
                .join(KbDocument, KbDocumentVersion.document_id == KbDocument.id)
                .join(KbFolder, KbDocument.folder_id == KbFolder.id)
                .outerjoin(KbChunk, KbRequirement.chunk_id == KbChunk.id)
            )
            if query.folder_ids:
                req_stmt = req_stmt.where(KbDocument.folder_id.in_(query.folder_ids))
            for req, doc, version, folder, chunk in db.execute(req_stmt).all():
                haystack = f"{req.summary}\n{req.normative_text}"
                lexical_score = self._score(haystack, terms)
                vector_score = self._vector_score(query_vector, req.applicability, haystack)
                discipline_boost = self._discipline_boost(discipline_filter, req.discipline_tags)
                if lexical_score <= 0 and vector_score < 0.08:
                    continue
                score = (
                    settings.retriever_lexical_weight * lexical_score
                    + settings.retriever_vector_weight * 1.15 * vector_score
                    + discipline_boost
                    + 0.35
                )
                results.append(
                    SearchResult(
                        source_type="kb_requirement",
                        source_id=req.id,
                        title=doc.title,
                        score=score,
                        snippet=snippet(haystack, terms),
                        metadata={
                            "document_id": doc.id,
                            "folder_id": folder.id,
                            "folder_name": folder.name,
                            "version_id": version.id,
                            "version": version.version_label,
                            "chunk_id": req.chunk_id,
                            "requirement_key": req.requirement_key,
                            "page_number": chunk.page_number if chunk else None,
                            "section_number": chunk.section_number if chunk else None,
                            "section_title": chunk.section_title if chunk else None,
                        },
                    )
                )

        candidate_limit = max(settings.retriever_candidate_limit, query.limit * 2)
        return sorted(results, key=lambda item: item.score, reverse=True)[:candidate_limit]

    # ------------------------------------------------------------------
    # Scoring helpers shared across paths
    # ------------------------------------------------------------------

    def _score(self, text_value: str, terms: list[str]) -> float:
        if not text_value:
            return 0
        tokens = tokenize(text_value)
        if not tokens:
            return 0
        counts: dict[str, int] = {}
        for token in tokens:
            counts[token] = counts.get(token, 0) + 1
        score = 0.0
        token_count = len(tokens)
        for term in terms:
            freq = counts.get(term, 0)
            if freq:
                score += (1 + math.log(freq)) / math.sqrt(token_count)
            elif term in text_value.lower():
                score += 0.05
        return score

    def _vector_score(
        self, query_vector: list[float], metadata: dict[str, Any] | None, text_value: str
    ) -> float:
        embedding = (metadata or {}).get("_embedding") or (metadata or {}).get("embedding")
        if not isinstance(embedding, list):
            embedding = self.embedder.embed(text_value)
        try:
            return max(0.0, cosine_similarity(query_vector, [float(value) for value in embedding]))
        except (TypeError, ValueError):
            return 0.0

    def _discipline_boost(self, requested: set[str], candidate: list[str] | None) -> float:
        if not requested or not candidate:
            return 0.0
        candidate_set = {item.lower() for item in candidate}
        requested_set = {item.lower() for item in requested}
        if candidate_set.intersection(requested_set):
            return 0.3
        if any(part in " ".join(candidate_set) for item in requested_set for part in item.split("-")):
            return 0.12
        return 0.0


def get_retriever() -> HybridRetriever:
    return HybridRetriever(embedder=get_embedding_provider(), reranker=get_reranker())
