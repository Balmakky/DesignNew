"""Re-embed every KB chunk and requirement against the currently-active
embedding provider.

Why: chunks and requirements ingested while the deterministic ``hashed``
embedder was active have stored embeddings that look like vectors but
carry no semantic structure (it's a hash function used for tests).
After flipping ``EMBEDDING_PROVIDER`` to a real provider (OpenAI's
text-embedding-3-large), the *new* embeddings produce real cosine-
similarity matches but the *old* ones in the DB don't, so the vector
half of hybrid retrieval contributes essentially nothing. Result: every
search hit collapses to "lexical-only" with the same RRF score.

This script does ONLY the embedding refresh. No chunking, no LLM
extraction, no document re-parse. It walks every row, re-computes the
vector against the active provider, and writes the result into both
the JSON metadata column (kept as a fallback for the SQLite/Python
retriever path) and the pgvector ``embedding`` column (the fast path).

Usage from inside the api container::

    docker compose exec api python -m app.scripts.reembed_kb

Optional flags::

    --batch-size 64   how many texts to send to the embedding API per call
    --version-id xx   limit to a specific KbDocumentVersion (UUID)
    --document-id xx  limit to a specific KbDocument (UUID; all versions)
    --skip-chunks     re-embed requirements only
    --skip-reqs       re-embed chunks only
    --dry-run         report what would happen without writing
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from typing import Iterable, Sequence

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import KbChunk, KbDocument, KbDocumentVersion, KbRequirement
from app.services.embeddings import get_embedding_provider
from app.services.ingestion import _persist_pgvector

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("reembed_kb")


def _chunked(seq: Sequence, n: int) -> Iterable[list]:
    for i in range(0, len(seq), n):
        yield list(seq[i : i + n])


def reembed_chunks(
    db,
    embedder,
    *,
    batch_size: int = 64,
    version_filter: str | None = None,
    document_filter: str | None = None,
    dry_run: bool = False,
) -> int:
    """Re-embed every kb_chunk that matches the filter.

    Returns the number of chunks updated. Writes to both
    ``metadata_json["embedding"]`` and the pgvector column.
    """
    q = select(KbChunk)
    if version_filter:
        q = q.where(KbChunk.document_version_id == version_filter)
    if document_filter:
        version_ids = list(
            db.scalars(
                select(KbDocumentVersion.id).where(
                    KbDocumentVersion.document_id == document_filter
                )
            )
        )
        if not version_ids:
            return 0
        q = q.where(KbChunk.document_version_id.in_(version_ids))

    chunks = list(db.scalars(q))
    if not chunks:
        return 0

    logger.info("re-embedding %d chunks (batch_size=%d)", len(chunks), batch_size)

    updated = 0
    started = time.time()
    for batch in _chunked(chunks, batch_size):
        texts = [c.text or "" for c in batch]
        if dry_run:
            updated += len(batch)
            continue

        try:
            vectors = embedder.embed_batch(texts)
        except Exception:
            logger.exception("Embedding batch failed; skipping %d chunks", len(batch))
            continue

        # Update JSON metadata + collect for pgvector batch upsert.
        pgvec_payload: dict[str, list[float]] = {}
        for chunk, vec in zip(batch, vectors):
            meta = dict(chunk.metadata_json or {})
            meta["embedding"] = vec
            meta["embedding_provider"] = embedder.label
            chunk.metadata_json = meta
            pgvec_payload[chunk.id] = vec

        db.flush()
        if pgvec_payload:
            _persist_pgvector(db, "kb_chunks", pgvec_payload)
        db.commit()

        updated += len(batch)
        rate = updated / max(0.001, time.time() - started)
        logger.info(
            "  chunks: %d/%d  (%.1f rows/sec, %s)",
            updated,
            len(chunks),
            rate,
            embedder.label,
        )

    return updated


def reembed_requirements(
    db,
    embedder,
    *,
    batch_size: int = 64,
    version_filter: str | None = None,
    document_filter: str | None = None,
    dry_run: bool = False,
) -> int:
    """Re-embed every kb_requirement that matches the filter.

    Embedding text matches the ingestion pipeline:
    ``f"{summary}\\n{normative_text}"``. Writes to both
    ``applicability["_embedding"]`` and the pgvector column.
    """
    q = select(KbRequirement)
    if version_filter:
        q = q.where(KbRequirement.document_version_id == version_filter)
    if document_filter:
        version_ids = list(
            db.scalars(
                select(KbDocumentVersion.id).where(
                    KbDocumentVersion.document_id == document_filter
                )
            )
        )
        if not version_ids:
            return 0
        q = q.where(KbRequirement.document_version_id.in_(version_ids))

    reqs = list(db.scalars(q))
    if not reqs:
        return 0

    logger.info("re-embedding %d requirements (batch_size=%d)", len(reqs), batch_size)

    updated = 0
    started = time.time()
    for batch in _chunked(reqs, batch_size):
        texts = [
            f"{r.summary or ''}\n{r.normative_text or ''}".strip()
            for r in batch
        ]
        if dry_run:
            updated += len(batch)
            continue

        try:
            vectors = embedder.embed_batch(texts)
        except Exception:
            logger.exception(
                "Embedding batch failed; skipping %d requirements", len(batch)
            )
            continue

        pgvec_payload: dict[str, list[float]] = {}
        for req, vec in zip(batch, vectors):
            applicability = dict(req.applicability or {})
            applicability["_embedding"] = vec
            applicability["_embedding_provider"] = embedder.label
            req.applicability = applicability
            pgvec_payload[req.id] = vec

        db.flush()
        if pgvec_payload:
            _persist_pgvector(db, "kb_requirements", pgvec_payload)
        db.commit()

        updated += len(batch)
        rate = updated / max(0.001, time.time() - started)
        logger.info(
            "  requirements: %d/%d  (%.1f rows/sec, %s)",
            updated,
            len(reqs),
            rate,
            embedder.label,
        )

    return updated


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--batch-size",
        type=int,
        default=64,
        help="Texts per embedding API call. Default 64.",
    )
    parser.add_argument(
        "--version-id",
        default=None,
        help="Limit to a single KbDocumentVersion id.",
    )
    parser.add_argument(
        "--document-id",
        default=None,
        help="Limit to all versions of a single KbDocument id.",
    )
    parser.add_argument(
        "--skip-chunks",
        action="store_true",
        help="Skip kb_chunks; re-embed requirements only.",
    )
    parser.add_argument(
        "--skip-reqs",
        action="store_true",
        help="Skip kb_requirements; re-embed chunks only.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Walk the rows and report counts without writing anything.",
    )
    args = parser.parse_args()

    embedder = get_embedding_provider()
    logger.info("Active embedding provider: %s", embedder.label)
    if embedder.label.startswith("hashed"):
        logger.error(
            "Embedding provider is still 'hashed' — re-embedding would "
            "produce the same useless vectors. Set EMBEDDING_PROVIDER=openai "
            "(or another real provider) and recreate the containers before "
            "running this script."
        )
        return 2

    with SessionLocal() as db:
        # Show document scope so the operator knows what's being touched.
        version_q = select(KbDocumentVersion, KbDocument).join(
            KbDocument, KbDocumentVersion.document_id == KbDocument.id
        )
        if args.version_id:
            version_q = version_q.where(KbDocumentVersion.id == args.version_id)
        elif args.document_id:
            version_q = version_q.where(KbDocument.id == args.document_id)
        rows = list(db.execute(version_q))
        if not rows:
            logger.error("No KB document versions matched the filter.")
            return 1
        logger.info("Targeting %d document version(s):", len(rows))
        for ver, doc in rows:
            logger.info("  - %s  (%s, version %s)", doc.title, ver.id, ver.version_label)

        total_chunks = 0
        total_reqs = 0
        if not args.skip_chunks:
            total_chunks = reembed_chunks(
                db,
                embedder,
                batch_size=args.batch_size,
                version_filter=args.version_id,
                document_filter=args.document_id,
                dry_run=args.dry_run,
            )
        if not args.skip_reqs:
            total_reqs = reembed_requirements(
                db,
                embedder,
                batch_size=args.batch_size,
                version_filter=args.version_id,
                document_filter=args.document_id,
                dry_run=args.dry_run,
            )

    logger.info(
        "Done. %d chunks + %d requirements re-embedded (%s).",
        total_chunks,
        total_reqs,
        "dry-run" if args.dry_run else "committed",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
