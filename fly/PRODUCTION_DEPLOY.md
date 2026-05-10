# WhiteHelmet — production deploy runbook

End-to-end first-deploy guide. Once you've done this once, day-to-day
deploys are just `fly deploy` per app.

---

## 1. External accounts you need

| Service | Why | Sign up |
|---|---|---|
| Fly.io | Hosts api / workers / web | https://fly.io/app/sign-up |
| Cloudflare | DNS, R2 object storage | https://dash.cloudflare.com/sign-up |
| Resend | Transactional email (signup verify, invites, reset) | https://resend.com/signup |
| Sentry (recommended) | Error tracking | https://sentry.io/signup/ |
| Anthropic | LLM provider | https://console.anthropic.com |
| OpenAI | Embeddings + fallback LLM | https://platform.openai.com |

You'll also need a domain. `app.<yourdomain>` (the web app) and `api.<yourdomain>` (the API) is the recommended layout.

## 2. Provision Fly apps

From the project root, with `flyctl` installed and authed:

```bash
# Create the four apps without deploying (we need to set secrets first).
fly launch --no-deploy --config fly/api/fly.toml          --name whitehelmet-api          --copy-config
fly launch --no-deploy --config fly/worker/fly.toml       --name whitehelmet-worker       --copy-config
fly launch --no-deploy --config fly/worker-fast/fly.toml  --name whitehelmet-worker-fast  --copy-config
fly launch --no-deploy --config fly/web/fly.toml          --name whitehelmet-web          --copy-config
```

## 3. Provision Postgres + Redis

```bash
# Postgres with pgvector — we'll enable the extension after attach.
fly postgres create --name whitehelmet-pg --region fra --vm-size shared-cpu-2x --volume-size 10
fly postgres attach whitehelmet-pg --app whitehelmet-api
fly postgres attach whitehelmet-pg --app whitehelmet-worker
fly postgres attach whitehelmet-pg --app whitehelmet-worker-fast

# Enable pgvector inside the cluster
fly postgres connect --app whitehelmet-pg
postgres=> CREATE EXTENSION IF NOT EXISTS vector;
postgres=> \q

# Redis — Upstash (Fly's first-party integration)
fly redis create --name whitehelmet-redis --region fra
# Copy the connection URL it prints.
```

Set `REDIS_URL` on all three Python apps:

```bash
fly secrets set REDIS_URL='redis://default:...@...upstash.io:6379' --app whitehelmet-api
fly secrets set REDIS_URL='redis://default:...@...upstash.io:6379' --app whitehelmet-worker
fly secrets set REDIS_URL='redis://default:...@...upstash.io:6379' --app whitehelmet-worker-fast
```

## 4. Provision Cloudflare R2 storage

In the Cloudflare dashboard:

1. **R2 → Create bucket** — name it `whitehelmet-prod-storage` (matches the secrets template).
2. **R2 → Manage R2 API Tokens → Create token** — scope to *Object Read & Write*, **only the bucket above**, no other.
3. Copy the *Access Key ID*, *Secret Access Key*, and the *S3 endpoint URL* (looks like `https://<account-id>.r2.cloudflarestorage.com`).

## 5. Set production secrets

Edit `fly/secrets.template` (locally, **don't commit it**) with real values, then:

```bash
# Generate AUTH_SECRET
python -c "import secrets; print(secrets.token_hex(32))"
# Paste it into the template

# Apply to every app that needs them
for app in whitehelmet-api whitehelmet-worker whitehelmet-worker-fast; do
  fly secrets set --app $app \
    AUTH_SECRET='...' \
    ANTHROPIC_API_KEY='sk-ant-...' \
    OPENAI_API_KEY='sk-...' \
    RESEND_API_KEY='re_...' \
    EMAIL_FROM_ADDRESS='WhiteHelmet AI <noreply@yourdomain.com>' \
    S3_ENDPOINT_URL='https://<account>.r2.cloudflarestorage.com' \
    S3_ACCESS_KEY_ID='...' \
    S3_SECRET_ACCESS_KEY='...' \
    S3_BUCKET='whitehelmet-prod-storage' \
    PUBLIC_APP_URL='https://app.yourdomain.com' \
    SENTRY_DSN='https://...@...ingest.sentry.io/...'
done
```

## 6. Domain + DNS

Pointing `app.yourdomain.com` at `whitehelmet-web` and `api.yourdomain.com` at `whitehelmet-api`:

```bash
fly certs create app.yourdomain.com --app whitehelmet-web
fly certs create api.yourdomain.com --app whitehelmet-api
fly certs show app.yourdomain.com --app whitehelmet-web   # prints the AAAA + A records to add
```

Add the AAAA + A records in Cloudflare DNS (orange-cloud OFF on first issuance so Let's Encrypt can validate; you can flip it back on after).

Once `fly certs show` reports `Verified`, the domain is live.

## 7. First deploy

```bash
fly deploy --config fly/api/fly.toml          --app whitehelmet-api
# release_command runs `alembic upgrade head` automatically — first deploy creates every table.
fly deploy --config fly/worker/fly.toml       --app whitehelmet-worker
fly deploy --config fly/worker-fast/fly.toml  --app whitehelmet-worker-fast
fly deploy --config fly/web/fly.toml          --app whitehelmet-web
```

## 8. Smoke test

1. Open `https://app.yourdomain.com` — you should land on the login page (real auth is on because `AUTH_SECRET` is set).
2. Click *Sign up*, create the first account. You're the Owner of a freshly-created org.
3. Check your inbox for the verification email (sent by Resend). Click the link — `/verify` confirms.
4. Create a project. KB is empty — go to Knowledge Hub and upload a code book.
5. Create a session, upload a design package, run a review.

## 9. Day-to-day deploys

After this, deploying a code change is a one-liner per app:

```bash
fly deploy --config fly/api/fly.toml --app whitehelmet-api
```

Migrations run automatically because of `release_command`. If a migration fails, the deploy aborts and the previous machines stay live.

## 10. Backups

Fly Postgres takes daily snapshots automatically (5-day retention on shared-cpu plans). Verify with:

```bash
fly postgres backups list --app whitehelmet-pg
```

For longer retention or PITR, upgrade the cluster or wire a nightly `pg_dump` → R2 archive bucket. Quarterly restore drill — actually restore the latest snapshot to a staging cluster and verify integrity. Without that rehearsal, "we have backups" is a lie that catches up to you on day one of a real incident.

R2 versioning — enable on the bucket in the Cloudflare dashboard so accidental object overwrites are recoverable.

## 11. Common operations

```bash
# Tail logs from a single app
fly logs --app whitehelmet-api

# Open a shell on a running api machine
fly ssh console --app whitehelmet-api

# Run a one-off command in the api container (alembic, scripts, etc.)
fly ssh console --app whitehelmet-api --command 'alembic current'

# Scale workers up under load
fly scale count 3 --app whitehelmet-worker

# Roll a single app back to the previous release
fly releases --app whitehelmet-api
fly releases revert <id> --app whitehelmet-api
```

---

If something breaks during first deploy, the most common culprits are:

1. **`alembic upgrade head` fails** — tail the deploy logs, look for missing `pgvector` extension (run `CREATE EXTENSION vector` per step 3) or a column-already-exists error (clean DB needed for first deploy on a previously-attached cluster).
2. **CORS errors from web → api** — `app.add_middleware(CORSMiddleware, allow_origins=…)` in `apps/api/app/main.py` currently allows only localhost. For production add your frontend domain there or set the env-driven `ALLOWED_ORIGINS` (TODO if not present).
3. **Email links go to localhost** — `PUBLIC_APP_URL` not set on the api app. `fly secrets set PUBLIC_APP_URL=… --app whitehelmet-api`.
4. **Verify / reset emails not arriving** — check `RESEND_API_KEY` is set; verify the sender domain in Resend; check Resend dashboard for bounces.

For ongoing issues: errors land in Sentry; logs are in `fly logs`; metrics are in Fly's dashboard.
