# ConstructIQ Compliance Platform

Production-minded MVP for AI-assisted construction design analysis and compliance review.

## What Is Included

- FastAPI backend with SQLAlchemy models, upload APIs, KB CRUD, session CRUD, review runs, grounded chat, annotations, and exports.
- Deterministic review pipeline with modular classifier, planner, retriever, evidence matcher, synthesizer, and verifier services.
- Hybrid retrieval stack: BM25 (Postgres `tsvector` + GIN) plus dense vector (pgvector `ivfflat` cosine) fused with Reciprocal Rank Fusion, pluggable OpenAI embeddings with a deterministic hashed fallback, and an optional LLM reranker.
- Next.js + TypeScript + Tailwind frontend with dashboard, session setup, KB admin, review workspace, chat, citations, and export controls.
- Docker Compose for Postgres (pgvector image), Redis, API, worker, and web.
- Alembic migrations (including the hybrid-search / pgvector upgrade), seed data, tests, and architecture docs.

## Local Development

```bash
cp .env.example .env
docker compose up --build
```

Then open:

- Web: http://localhost:3000
- API docs: http://localhost:8000/docs

The API also runs with SQLite for quick local tests if `DATABASE_URL` is not set:

```bash
cd apps/api
python -m venv .venv
source .venv/bin/activate
pip install -e ../../[api]
uvicorn app.main:app --reload
```

## MVP Flow

1. Create or open a review session.
2. Upload design PDFs/images and context PDFs.
3. Add KB folders and regulation documents.
4. Run ingestion for uploaded regulation files.
5. Answer generated clarification questions.
6. Select KB folders and launch a review.
7. Inspect issues, citations, evidence, reasoning, annotations, and grounded chat.
8. Export JSON or a human-readable Markdown report.

## Hybrid Retrieval

The retrieval layer is dialect-aware and gracefully degrades:

- **Postgres (production):** per-query runs a BM25 search (`ts_rank_cd` over generated `lexical_tsv` columns, GIN-indexed) and a vector search (`1 - (embedding <=> qvec)` cosine, IVFFLAT-indexed), then fuses the two rankings with [Reciprocal Rank Fusion](https://plg.uwaterloo.ca/~gvcormac/cormacksigir09-rrf.pdf) at `k = RETRIEVER_RRF_K` (default 60). An optional LLM reranker re-scores the fused top-K.
- **SQLite / un-backfilled KB (dev + tests):** a portable Python path computes a TF-ish lexical score plus cosine against embeddings stored in `metadata_json["embedding"]`, combines them with the configured weights, and applies the same discipline/requirement boosts.

Embeddings come from a pluggable provider. Set `EMBEDDING_PROVIDER=openai` with `OPENAI_API_KEY` to use `text-embedding-3-large` at the configured dimensions; if the key is missing or the call fails, we fall back to a deterministic BLAKE2b hashed embedder with the same dimensionality so ingestion and search never crash. Vectors are written to both `metadata_json["embedding"]` (portable JSON) and the pgvector column (Postgres only).

Relevant settings (`.env`):

```
EMBEDDING_PROVIDER=openai            # or "hashed" for no-network dev/tests
OPENAI_EMBEDDING_MODEL=text-embedding-3-large
OPENAI_EMBEDDING_DIMENSIONS=1536
EMBEDDING_BATCH_SIZE=64
RETRIEVER_RRF_K=60
RETRIEVER_LEXICAL_WEIGHT=1.0
RETRIEVER_VECTOR_WEIGHT=1.0
RETRIEVER_CANDIDATE_LIMIT=40
RERANKER_ENABLED=false
RERANKER_TOP_K=12
```

After changing the embedding provider or `OPENAI_EMBEDDING_DIMENSIONS`, re-embed existing vectors in place (scoped to your organization):

```bash
curl -X POST http://localhost:8000/api/admin/reembed \
  -H "Content-Type: application/json" \
  -d '{"folder_ids": [], "document_version_ids": []}'
```

`GET /api/system/config` exposes the active embedding provider, dimensions, reranker, and RRF constant so you can verify the stack after deploy.

## Architecture Notes

See [docs/architecture.md](docs/architecture.md) for implementation decisions, extension points, and current MVP tradeoffs.

