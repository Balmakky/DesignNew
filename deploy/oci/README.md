# OCI Deployment Package — WhiteHelmet AI Design Analysis

This folder is the handoff package for deploying the platform on
Oracle Cloud Infrastructure. Everything you need is in here.

## Read in this order

1. **[`ARCHITECTURE.md`](./ARCHITECTURE.md)** — what the platform is,
   what services it runs, and how they talk. Start here.
2. **[`ENV_REFERENCE.md`](./ENV_REFERENCE.md)** — every environment
   variable, what it does, what to set in production.
3. **[`DEPLOYMENT_RUNBOOK.md`](./DEPLOYMENT_RUNBOOK.md)** —
   step-by-step OCI provisioning + first-deploy walkthrough.
4. **[`docker-compose.prod.yml`](./docker-compose.prod.yml)** — the
   service definitions in compose form. Use as-is on a single OCI
   Container Instance, or as the source of truth when writing OKE
   (Kubernetes) manifests.
5. **[`.env.example`](./.env.example)** — fill-in template for the
   env block.

## What you're deploying

- 1 Postgres 16+ database (with `pgvector` extension)
- 1 Redis 7
- 1 Object Storage bucket (S3-compatible API)
- 4 application containers, all built from this repo:
  - `api` — FastAPI / uvicorn
  - `worker` — mixed-mode background worker
  - `worker-fast` — high-priority background worker
  - `web` — Next.js 14 frontend

Plus three external SaaS dependencies (already accounts-set-up,
keys included in the handoff secrets bundle):

- Anthropic — Claude Opus / Sonnet / Haiku
- OpenAI — embeddings only
- Resend — transactional email

## What's *not* in here

- Application code — that's in `apps/api/` and `apps/web/` at the
  repo root.
- Local-dev compose file — that's at the repo root as
  `docker-compose.yml`.
- The earlier Fly.io setup we did — that's in `../fly/`. **Treat it
  as historical reference only**; we abandoned Fly mid-deployment in
  favour of this OCI handoff.

## Owner of this codebase

Badr (b.g.almakky@gmail.com). Ping with questions about the
application; ops questions about OCI itself stay with the dev team.

## Status

- ✅ Application code is production-ready (auth, RBAC, audit log,
  org invites, email flows all wired)
- ✅ Migrations work end-to-end (`scripts/upgrade_db.py` handles
  fresh + existing DBs)
- ✅ All env vars documented
- ✅ Multi-stage production Dockerfiles for both api and web
- ⏳ DNS + TLS cert issuance — needs your domain
- ⏳ Backup + restore drill — needs to run before customers onboard
- ⏳ Sentry project — create before launch (DSN goes into Vault)

## What "production-ready" means here

- **Auth**: real signup/login with verified email, password reset,
  org-scoped roles (Owner / Member), invite flow with signed tokens.
- **RBAC**: KB and Projects shared at org level (only Owners can
  create/edit/delete projects); Submissions/sessions are user-private.
- **Audit log**: all auth events + sensitive ops written to
  `audit_log` table.
- **Email**: Resend integrated with token-signed verify / reset /
  invite links.
- **Storage**: S3-compatible adapter — works with R2, OCI Object
  Storage, AWS S3, MinIO. Endpoint URL is the only thing that
  changes.
- **Migrations**: smart bootstrap script handles fresh and existing
  DBs cleanly.
- **Worker priority lanes**: foreground user work doesn't queue
  behind background ingestion.
- **Vision-grounded review**: agentic tool-use loop where Claude
  fetches and reads design sheets before writing findings.
