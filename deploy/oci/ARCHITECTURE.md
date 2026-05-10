# Architecture — WhiteHelmet AI Design Analysis

One-page reference for the dev team taking this to OCI. Read this
**before** the deployment runbook — it explains *what* you're deploying
and *why* the pieces are split the way they are.

## System diagram

```
                                       ┌─────────────────────────────┐
                                       │  Browser (firm staff)       │
                                       └──────────────┬──────────────┘
                                                      │ HTTPS
                                                      ▼
                                  ┌────────────────────────────────────┐
                                  │  Load Balancer (TLS termination)   │
                                  │   OCI Load Balancer + Certificates │
                                  └──────────────┬─────────────────────┘
                                                 │
                                                 ▼
                                  ┌────────────────────────────────────┐
                                  │  web — Next.js 14 (Node 20)        │
                                  │  Container, port 3000              │
                                  │  • Renders all UI                  │
                                  │  • Proxies /api/* → api over the   │
                                  │    private subnet                  │
                                  └──────────────┬─────────────────────┘
                                                 │ private
                                                 ▼
       ┌─────────────────────────────────────────────────────────────────┐
       │  api — FastAPI / uvicorn (Python 3.12)                          │
       │  Container, port 8000                                           │
       │  • All business logic + auth                                    │
       │  • Enqueues background work to Redis (via app.tasks queue)      │
       │  • release_command runs `python scripts/upgrade_db.py` on every │
       │    deploy — creates the schema on first boot, alembic upgrade   │
       │    head thereafter                                              │
       └─────────┬─────────────────────────┬───────────────────┬─────────┘
                 │                         │                   │
                 ▼                         ▼                   ▼
       ┌──────────────────┐     ┌──────────────────┐   ┌──────────────────┐
       │ PostgreSQL 16+   │     │  Redis 7         │   │ Object storage   │
       │ pgvector ext     │     │  Task queue +    │   │ (S3-compatible)  │
       │                  │     │  ephemeral state │   │                  │
       │ OCI PostgreSQL   │     │ OCI Cache for    │   │ OCI Object       │
       │   Database       │     │   Redis  -or-    │   │   Storage with   │
       │  (or self-host   │     │ self-hosted      │   │   S3 Compat API  │
       │   on Compute VM, │     │ on Compute VM    │   │                  │
       │   if pgvector    │     │                  │   │                  │
       │   missing)       │     │                  │   │                  │
       └──────────────────┘     └─────────┬────────┘   └─────────┬────────┘
                                          │                      │
                                          ▼                      │
                              ┌────────────────────────┐         │
                              │  worker — same image   │         │
                              │  as api, runs          │         │
                              │  `python -m app.worker`│         │
                              │                        │         │
                              │  WORKER_MIN_PRIORITY=0 │         │
                              │  Picks any task        │         │
                              │  (KB ingestion etc.)   │         │
                              └────────────┬───────────┘         │
                                           │                     │
                                           ▼                     │
                              ┌────────────────────────┐         │
                              │  worker-fast — same    │◄────────┘
                              │  image, dedicated lane │
                              │                        │
                              │  WORKER_MIN_PRIORITY=5 │
                              │  Reserves capacity for │
                              │  user-foreground work  │
                              │  (review launches,     │
                              │   submission upload    │
                              │   extraction)          │
                              └────────────────────────┘

External services (SaaS — same on every cloud):
  • Anthropic API   — Claude (Opus / Sonnet / Haiku) for synthesis,
                      ingestion, vision-grounded review
  • OpenAI API      — embeddings (text-embedding-3-large)
  • Resend          — transactional email (signup verify, invites,
                      password reset)
  • Sentry          — error tracking (optional but recommended)
```

## Service responsibilities

| Service       | Image / runtime                       | What it does                                        | Stateful? |
|---------------|---------------------------------------|-----------------------------------------------------|-----------|
| `web`         | `apps/web/Dockerfile` (Node 20)       | Next.js UI; proxies `/api/*` to api.                | No        |
| `api`         | `apps/api/Dockerfile` (Python 3.12)   | All business logic, auth, REST API. Health: `GET /healthz`. | No |
| `worker`      | Same image as api                     | Mixed-mode background worker. Picks any task ≥ priority 0. | No |
| `worker-fast` | Same image as api                     | Foreground worker. Picks tasks ≥ priority 5 only — reserves capacity for user-initiated work. | No |
| `postgres`    | `pgvector/pgvector:pg16` or managed   | All persistent state. pgvector required for embeddings. | **Yes** — backups required. |
| `redis`       | `redis:7-alpine` or managed           | Task queue (`app.tasks` table is in Postgres; Redis is for ephemeral lock state and pubsub). | No (rebuildable) |
| Object storage | OCI Object Storage (S3 compat)       | Uploaded design PDFs, KB documents, generated reports. | **Yes** — backups required. |

## Why three Python services from the same image?

Same code, different `command` and `WORKER_MIN_PRIORITY`:

- **`api`** — runs `uvicorn app.main:app`. HTTP only. Doesn't pull
  background tasks.
- **`worker`** — runs `python -m app.worker` with
  `WORKER_MIN_PRIORITY=0`. Picks any task — KB ingestion, embedding
  computation, vision extraction. Scale this horizontally for
  throughput.
- **`worker-fast`** — same `python -m app.worker` but with
  `WORKER_MIN_PRIORITY=5`. Only picks high-priority tasks (review
  execution, submission file extraction). Keeps a reserved slot so
  "Launch review" never queues behind a 200-PDF KB ingestion job.

Run **at least 1 of each** in production. Add more `worker` replicas
under heavy KB ingestion load.

## Networking

- **Public ingress**: only the `web` container. Port 3000 (or whatever
  your load balancer fronts on 443). Everything else lives in a
  private subnet.
- **`web` → `api`**: HTTP on the private network. `INTERNAL_API_URL`
  env var (default `http://api:8000`) is baked into the Next.js
  routes manifest at build time.
- **`api` / `worker` → `postgres`**: `DATABASE_URL`. Use psycopg
  (v3) URL form: `postgresql+psycopg://user:pass@host:5432/db`.
- **`api` / `worker` → `redis`**: `REDIS_URL`. Standard
  `redis://host:6379/0` form.
- **`api` / `worker` → object storage**: `STORAGE_BACKEND=s3` plus
  `S3_*` env vars pointing at OCI Object Storage's S3 Compatibility
  endpoint.

## Data flow (review pipeline, the hot path)

1. User uploads design PDFs via `web` → multipart POST to `api`.
2. `api` writes file bytes to object storage, creates DB rows,
   enqueues `submission_file_extract` tasks (priority 5).
3. `worker-fast` picks them up, runs PDF extraction (PyMuPDF +
   optional Claude vision for scanned pages), writes extracted
   chunks back to Postgres.
4. User clicks "Launch review" → `api` enqueues `review_execution`
   (priority 5). `worker-fast` picks it up.
5. Review engine: planner → topic clustering → per-finding synthesis
   (Claude Sonnet, 4-way concurrent) → vision-grounded tool-use
   loop (Claude opens design sheets and looks at them) → self-
   critique pass → write findings to DB.
6. Frontend polls progress via SSE or short-poll.

## Migration handling

Don't run `alembic upgrade head` directly on first boot — the
historical migration `0001_initial_schema` was regenerated and
DuplicateColumns later migrations. Use the bootstrap script:

```
release_command = "python scripts/upgrade_db.py"
```

The script detects fresh vs. existing DB and does the right thing
(`Base.metadata.create_all` + `alembic stamp head` on fresh,
`alembic upgrade head` on existing). See `apps/api/scripts/upgrade_db.py`
for the full rationale.

## Read next

- [`ENV_REFERENCE.md`](./ENV_REFERENCE.md) — every env var.
- [`DEPLOYMENT_RUNBOOK.md`](./DEPLOYMENT_RUNBOOK.md) — concrete OCI
  provisioning steps.
- [`docker-compose.prod.yml`](./docker-compose.prod.yml) — the
  service definitions in compose form. Use as-is on a single OCI
  Container Instance, or as a reference when writing OKE manifests.
