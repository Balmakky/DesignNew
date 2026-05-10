# Environment Variable Reference

Every env var the platform reads, what it does, and what to set it to
in production. Source of truth: `apps/api/app/core/config.py`. If a
new var lands there, add it here too.

Convention: env vars are upper-snake versions of the field names in
`Settings`. So `database_url` → `DATABASE_URL`, etc.

---

## 1. Required (app will not function without these)

| Variable | Used by | What it is | Production value |
|---|---|---|---|
| `DATABASE_URL` | api, worker, worker-fast | Postgres connection string. **Must use the psycopg dialect prefix** — SQLAlchemy 2.0 needs it. | `postgresql+psycopg://USER:PASS@HOST:5432/DB` |
| `REDIS_URL` | api, worker, worker-fast | Redis connection string. | `redis://HOST:6379/0` |
| `AUTH_SECRET` | api | Secret used to sign session cookies. **Long random string** — generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. | 64+ char random string. |
| `AUTH_COOKIE_SECURE` | api | Drop the `Secure` cookie flag for localhost http. **Must be `true` in prod** (TLS-terminated). | `true` |
| `ANTHROPIC_API_KEY` | api, worker, worker-fast | Anthropic API key. Used by synthesis (Claude Sonnet 4.6), ingestion (Sonnet 4.6), analysis / chat (Sonnet 4.6), and the vision-grounded synthesis tool-use loop. | `sk-ant-...` |
| `GEMINI_API_KEY` | api, worker, worker-fast | Google AI Studio API key. Used by the KB-ingestion vision OCR — Gemini Flash 2.5 (cheap path) escalating to Gemini Pro 2.5 (premium). Required whenever `VISION_EXTRACTOR_MODEL_*` is a `gemini-*` id (the default). | `AIza...` |
| `OPENAI_API_KEY` | api, worker, worker-fast | OpenAI API key for embeddings. | `sk-proj-...` |
| `STORAGE_BACKEND` | api, worker, worker-fast | `local` (filesystem) or `s3` (S3-compatible). **Must be `s3` in prod.** | `s3` |
| `S3_ENDPOINT_URL` | api, worker, worker-fast | OCI Object Storage S3-compat endpoint. Region- and tenancy-specific. | `https://<NAMESPACE>.compat.objectstorage.<REGION>.oraclecloud.com` |
| `S3_ACCESS_KEY_ID` | api, worker, worker-fast | OCI Object Storage Customer Secret Key — Access Key. | OCI-generated. |
| `S3_SECRET_ACCESS_KEY` | api, worker, worker-fast | OCI Object Storage Customer Secret Key — Secret Key. | OCI-generated. |
| `S3_BUCKET` | api, worker, worker-fast | Bucket name for app uploads. | e.g. `whitehelmet-prod` |
| `RESEND_API_KEY` | api | Resend transactional email key. Without it, emails are logged to stdout instead of sent (signup verify / invites / password reset all break). | `re_...` |
| `EMAIL_FROM_ADDRESS` | api | `From` header on outbound mail. Must be on a domain you've verified in Resend. | `WhiteHelmet AI <noreply@YOUR-DOMAIN>` |
| `PUBLIC_APP_URL` | api | Public origin used to build email-embedded links (verify, invite, reset). | `https://app.YOUR-DOMAIN` |
| `INTERNAL_API_URL` | web (build-time) | Where the web container reaches the api over the private network. **Baked into the Next.js routes manifest at build time** — must be set as a Docker `--build-arg` or `ENV` in the builder stage. | `http://api:8000` |

## 2. Strongly recommended (production hygiene)

| Variable | Used by | What it is | Production value |
|---|---|---|---|
| `SENTRY_DSN` | api, worker, worker-fast | Sentry project DSN for error tracking. | Sentry-generated. |
| `SENTRY_ENVIRONMENT` | api, worker, worker-fast | Tag for environment in Sentry events. | `production` |
| `S3_REGION` | api, worker, worker-fast | OCI region; safe to leave `auto`. | `auto` |
| `S3_ADDRESSING_STYLE` | api, worker, worker-fast | `path` works for OCI, R2, MinIO, AWS. Don't change unless you know why. | `path` |
| `EMAIL_REPLY_TO` | api | Optional `Reply-To` header. Useful if `EMAIL_FROM_ADDRESS` is unmonitored. | `support@YOUR-DOMAIN` |

## 3. Worker tuning

| Variable | Default | What it does |
|---|---|---|
| `WORKER_MIN_PRIORITY` | `0` (mixed worker), `5` (fast worker) | Minimum task priority a worker process will pick up. Set per-process in your container definition. |
| `INGESTION_BATCH_SIZE` | `10` | Chunks per LLM call during requirement extraction. Don't raise above ~12 — JSON output gets fragile. |
| `INGESTION_CONCURRENCY` | `6` | Concurrent in-flight LLM calls during ingestion. Raise on Anthropic Tier 3+; lower on free trial. |

## 4. Model selection

All defaults are sensible. Override only when iterating on model choice.

| Variable | Default | Notes |
|---|---|---|
| `LLM_PROVIDER` | `anthropic` | `anthropic` (production) or `stub` (tests). |
| `ANTHROPIC_MODEL` | `claude-opus-4-7` | The "analysis" model — used by chat, KB Copilot, platform assistant. Low-volume, user-facing. |
| `ANTHROPIC_SYNTHESIS_MODEL` | `claude-sonnet-4-5` | Per-finding synthesis. High-volume — Sonnet is the cost/quality sweet spot. |
| `ANTHROPIC_INGESTION_MODEL` | `claude-haiku-4-5-20251001` | Bulk requirement extraction. ~20× cheaper than Opus. |
| `ANTHROPIC_BASE_URL` | `https://api.anthropic.com` | Override only for proxies. |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | Override only for Azure OpenAI / proxies. |
| `OPENAI_MODEL` | `gpt-4.1-mini` | Currently unused in main pipeline — kept for adapter symmetry. |

## 5. Embeddings + retrieval

| Variable | Default | Notes |
|---|---|---|
| `EMBEDDING_PROVIDER` | `hashed` (dev) | **Set to `openai` in prod.** `hashed` is for offline tests. |
| `OPENAI_EMBEDDING_MODEL` | `text-embedding-3-large` | 1536-dim embeddings; matches the pgvector column dimension. |
| `OPENAI_EMBEDDING_DIMENSIONS` | `1536` | Must match the `Vector(N)` column in `apps/api/app/models/`. Don't change without a reindex migration. |
| `EMBEDDING_BATCH_SIZE` | `64` | Chunks per OpenAI embedding call. Safe to leave. |
| `RETRIEVER_RRF_K` | `60` | Reciprocal-rank-fusion weight. Tune via the eval harness. |
| `RETRIEVER_LEXICAL_WEIGHT` | `1.0` | BM25 score weight. |
| `RETRIEVER_VECTOR_WEIGHT` | `1.0` | Vector cosine similarity weight. |
| `RETRIEVER_CANDIDATE_LIMIT` | `40` | Pre-rerank candidate pool size. |
| `RERANKER_ENABLED` | `false` | Cross-encoder reranker. Off by default — adds latency for marginal precision gain on this corpus. |
| `RERANKER_TOP_K` | `12` | If reranker is on, how many candidates to keep. |

## 6. Vision pipeline

| Variable | Default | Notes |
|---|---|---|
| `VISION_EXTRACTOR_ENABLED` | `true` | Vision-routed PDF extraction (cheap → premium → PyMuPDF fallback). |
| `VISION_EXTRACTOR_MODEL_CHEAP` | `gemini-2.5-flash` | First-pass model for clean pages. Set to `claude-haiku-4-5-20251001` to revert to Anthropic. |
| `VISION_EXTRACTOR_MODEL_PREMIUM` | `gemini-2.5-pro` | Escalation model for hard pages (bilingual / dense tables / mojibake). Set to `claude-sonnet-4-6` to revert to Anthropic. |
| `VISION_EXTRACTOR_QUALITY_THRESHOLD` | `0.8` | Pages below this auto-escalate to premium. Lower = save cost. |
| `VISION_EXTRACTOR_MAX_PAGES` | `200` | Hard cap to bound cost on accidentally-huge uploads. |
| `VISION_EXTRACTOR_PAGE_CONCURRENCY` | `4` | Per-document parallel page calls. |
| `VISION_SYNTHESIS_ENABLED` | `true` | Per-finding agentic vision-grounded synthesis. |
| `VISION_SYNTHESIS_MAX_PAGES_PER_FINDING` | `3` | Cap pages model can fetch per finding. |
| `VISION_SYNTHESIS_MAX_PAGES_PER_REVIEW` | `40` | Cap across the whole review. |
| `VISION_SYNTHESIS_MAX_ITERATIONS` | `3` | Tool-use loop iterations per finding. Each iteration = one Claude round-trip. |
| `CRITIQUE_ENABLED` | `true` | Self-critique pass after every finding. ~$0.02/finding; cuts false positives. Off-switchable. |

## 7. Auth

| Variable | Default | Notes |
|---|---|---|
| `AUTH_SESSION_DAYS` | `30` | Session cookie lifetime. Refreshed on every authed request. |
| `AUTH_COOKIE_NAME` | `wh_session` | Keep stable across deploys so existing sessions survive. |
| `DEV_AUTH_EMAIL` / `DEV_AUTH_NAME` | `admin@local.dev` / `Local Admin` | **Only used when `AUTH_SECRET` is unset** (dev-stub mode). Prod always sets `AUTH_SECRET` so these are inert. |

## 8. Docling (PDF parsing) workaround

| Variable | Default | Notes |
|---|---|---|
| `DISABLE_DOCLING` | unset | Set to `1` to skip Docling and use PyMuPDF instead. **Required on Apple Silicon Docker** (Rosetta x86_64 → ld.so dl-tls assertion crash). On native Linux x86_64, leave it unset and Docling works. |
| `MALLOC_ARENA_MAX` | unset | Set to `2` if you keep Docling enabled on a flaky environment. Mitigates the same TLS arena race. |
| `OMP_NUM_THREADS` | unset | Set to `1` alongside `MALLOC_ARENA_MAX=2` to keep libgomp from spawning the worker pool that trips dl-tls. |

On OCI native x86 Compute, you can probably leave all three unset.

## 9. Misc

| Variable | Default | Notes |
|---|---|---|
| `OBJECT_STORAGE_ROOT` | `../../storage` | Only used when `STORAGE_BACKEND=local`. Ignored when backend is `s3`. |
| `APPRYSE_LICENSE_KEY` | `""` | Optional — enables the Appryse PDF SDK if licensed. Platform falls back to PyMuPDF when empty. |
| `PORT` | `8000` (api) / `3000` (web) | Container listen port. |
| `PYTHONUNBUFFERED` | unset | Set to `1` so Python logs flush in real time to OCI Logging. |

---

## Generating a strong `AUTH_SECRET`

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Store in OCI Vault. Rotate on a known cadence (every 90 days is a
reasonable starting point) — rotating invalidates all in-flight
sessions, so plan accordingly.

## OCI Object Storage — getting the S3 endpoint

The S3 Compatibility endpoint format is:

```
https://<OBJECTSTORAGE_NAMESPACE>.compat.objectstorage.<REGION>.oraclecloud.com
```

Find your namespace with `oci os ns get`. Region is e.g. `me-jeddah-1`.
Generate a Customer Secret Key under your IAM user → "Customer
Secret Keys". The "Access Key" maps to `S3_ACCESS_KEY_ID`, the
generated secret maps to `S3_SECRET_ACCESS_KEY`.
