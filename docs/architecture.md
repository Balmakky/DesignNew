# Architecture

## Product Shape

ConstructIQ is implemented as a pragmatic modular monolith for the MVP:

- `apps/api`: FastAPI application, SQLAlchemy models, migrations, HTTP routes, service orchestration.
- `apps/worker`: worker entrypoint that executes the same ingestion/review/export pipelines outside request handlers.
- `apps/web`: Next.js operator UI.
- `packages/*`: shared contracts, prompts, configuration, and extension notes.

This avoids the operational cost of microservices while keeping hard service boundaries in code. Ingestion, document services, retrieval, review orchestration, storage, and chat are separate modules with typed inputs/outputs.

## Why This Stack

- FastAPI gives typed API boundaries, good OpenAPI output, and low ceremony for workflow APIs.
- SQLAlchemy keeps the schema explicit and enterprise-ready for Postgres while supporting SQLite for local tests.
- Postgres is the source of truth. Redis is included for queue/caching readiness; the MVP worker also supports synchronous execution for local simplicity.
- Next.js gives a fast, typed UI shell and can later support authenticated enterprise deployments.
- Appryse is isolated behind `DocumentService`. The core review engine receives normalized pages, snippets, and coordinates, not vendor-specific objects.

## Key Domain Model

The database is multi-tenant-ready:

- `organizations`, `users`, `memberships` prepare future RBAC.
- `sessions`, `session_files`, `session_answers` track review context (legacy V1 flow).
- `kb_folders`, `kb_documents`, `kb_document_versions`, `kb_chunks`, `kb_requirements` store searchable, versioned regulations.
- `review_runs`, `review_issues`, `issue_evidence` preserve traceability between design evidence and regulation evidence.
- `chat_threads`, `chat_messages`, `annotations`, `processing_tasks`, `audit_events` support collaboration, review overlays, jobs, and auditability.

### V2 foundation (Track T1 — migration 0003_v2_foundation)

Additive tables introduced to support the project-centric IA described in
`docs/product-v2-prd.md`:

- `projects`, `project_members` — long-lived containers scoped to an organization.
- `submissions`, `submission_files` — one design package version per submission inside a project.
- `applicability_records` — the structured Project Applicability Record (PAR).
- `jurisdictions`, `code_editions` — first-class scoping for retrieval and applicability.
- `finding_decisions`, `finding_comments` — audit trail and discussion on `review_issues`.
- `reports` — versioned deliverables per submission.

Additive columns on `review_issues` (`submission_id`, `decision`, `decision_reason`, `decision_by_id`, `decision_at`, `verifier_passed`, `clause_quote`, `applicability_snapshot`), `kb_requirements` (`applicability_predicate`, `code_edition_id`), and `review_runs` (`submission_id`, `reviewer_id`) make V2 triage and edition-scoped retrieval possible without breaking the V1 Session flow. The Session-based APIs continue to work until the UI migrates onto `/api/projects`, `/api/submissions`, and `/api/findings`.

## Review Engine

The engine is deterministic and graph-like:

1. `DocumentClassifier` infers design/context/regulatory document types and likely disciplines.
2. `ApplicabilityPlanner` narrows likely code scope from session facts, files, selected KB, and clarifications.
3. `HybridRetriever` combines lexical search, metadata filters, and vector-provider-ready interfaces.
4. `DesignEvidenceRetriever` finds matching snippets from design/context files.
5. `IssueSynthesizer` creates conservative structured issues only when supported by citations and evidence.
6. `IssueVerifier` demotes unsupported findings to `needs_more_info` or removes them.

No free-roaming agents are used. LLM providers can be plugged into module boundaries, but the MVP has a deterministic/stub provider so it runs locally.

## Retrieval Strategy

`HybridRetriever` is the single entry point used by review, chat, and evidence lookup. It is dialect-aware and has two execution paths that return the same `SearchResult` shape:

### Postgres path (pgvector + tsvector + RRF)

Migration `0002_hybrid_search` provisions the backing index structures on Postgres:

- `CREATE EXTENSION pgvector` and `embedding vector(EMBED_DIM)` columns on `kb_chunks` and `kb_requirements`, indexed with `ivfflat (embedding vector_cosine_ops)`.
- Generated `lexical_tsv tsvector` columns (`GENERATED ALWAYS AS to_tsvector('english', ...) STORED`) with GIN indexes for BM25-style search.

At query time the retriever runs two independent SQL queries:

- **Lexical:** `ts_rank_cd(lexical_tsv, plainto_tsquery('english', :q))` filtered by `lexical_tsv @@ plainto_tsquery(...)`.
- **Vector:** `1 - (embedding <=> CAST(:qvec AS vector))` ordered by the cosine distance operator so the IVFFLAT index is used.

The two ranked lists are fused with Reciprocal Rank Fusion at `RETRIEVER_RRF_K` (default 60). Scores are adjusted by a discipline boost (when the caller passes `discipline_tags`), a small requirement bump (normative text is higher-signal than raw chunks), and a section-number boost. The fused top-K then passes through the reranker.

### Python fallback (SQLite / un-backfilled KB)

When the dialect isn't Postgres or the `kb_chunks.embedding` column hasn't been populated yet (probed via `information_schema`), the retriever iterates candidates in Python: TF-ish lexical score via `_score`, cosine similarity against the embedding stored in `metadata_json["embedding"]` / `applicability["_embedding"]`, combined with `RETRIEVER_LEXICAL_WEIGHT` and `RETRIEVER_VECTOR_WEIGHT`. This keeps tests and SQLite-backed dev functional with real vectors.

### Embeddings

`EmbeddingProvider` abstracts the concrete model. `OpenAIEmbeddingProvider` calls the OpenAI `/v1/embeddings` endpoint (`text-embedding-3-large` at `OPENAI_EMBEDDING_DIMENSIONS`, default 1536), batches via `EMBEDDING_BATCH_SIZE`, L2-normalises on write (so dot product equals cosine similarity), and falls back to `HashedEmbeddingProvider` on any error so ingestion never bricks. The hashed provider is deterministic (BLAKE2b buckets per token) and used by default in tests and offline dev.

Ingestion writes vectors to both `metadata_json["embedding"]` (portable JSON) and the pgvector column (Postgres only, via raw `CAST(:v AS vector)` UPDATEs). `POST /api/admin/reembed` recomputes both in-place after a provider or dimension change.

### Reranking

`Reranker` is a separate abstraction. `PassthroughReranker` is the default. `LLMReranker` calls the configured LLM with a schema-constrained prompt (`{"scores": [{"index": int, "score": float}]}`), folds the reranker score as the dominant term (`score * 10 + hybrid_score`) so strong reranker signal wins ties while hybrid ordering still breaks ties among near-matches, and falls back silently to hybrid ordering on LLM failure or malformed output. Set `RERANKER_ENABLED=true` to activate it.

### System introspection

`GET /api/system/config` surfaces the live `embedding_provider`, `embedding_dimensions`, `retriever_reranker`, and `retriever_rrf_k` so ops can verify that a deploy picked up the expected configuration.

## Document Handling And Appryse

`DocumentService` exposes normalized operations:

- extract pages/text
- provide page/snippet references
- return viewer descriptors
- create annotation payloads
- export reviewed PDFs when an adapter supports it

The current adapter uses local text extraction fallbacks and stores coordinates when available. Appryse can be added as an adapter without changing review logic.

## MVP Tradeoffs

- Local auth uses a dev header/session endpoint. RBAC tables exist but policy enforcement is intentionally simple.
- Background jobs are persisted and can be run by the worker. API endpoints may execute small jobs synchronously in dev for usability.
- PDF extraction falls back gracefully if parser libraries are absent. Real production should install a robust extractor and Appryse server/client integration.
- Issue generation is conservative and explainable, but not a replacement for professional review. The UI displays confidence, status, and evidence gaps first-class.

## Extension Points

- Replace `StubLLMProvider` with OpenAI/Azure/OpenRouter/etc. behind `LLMProvider`.
- Add S3 storage by implementing `ObjectStorage`.
- Swap `OpenAIEmbeddingProvider` for Voyage/Cohere/etc. behind `EmbeddingProvider` — dimensions and `is_real` are the only required invariants.
- Swap `LLMReranker` for a dedicated Cohere/Voyage rerank endpoint behind `Reranker`.
- Add IFC/DWG parsers behind `DocumentService`.
- Add enterprise auth by mapping identity-provider claims to `users`, `organizations`, and `memberships`.

