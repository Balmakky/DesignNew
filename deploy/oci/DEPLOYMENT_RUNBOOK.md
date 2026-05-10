# OCI Deployment Runbook

Step-by-step for taking this platform live on Oracle Cloud
Infrastructure. Written for an OCI engineer who knows OCI but is new
to this codebase.

> **Read first**: [`ARCHITECTURE.md`](./ARCHITECTURE.md). This runbook
> assumes you understand the seven services and how they talk.

---

## 0. Prerequisites

You need:

- An OCI tenancy with a compartment ready for this workload (the
  examples assume one called `whitehelmet-prod`).
- A region picked. Examples use `me-jeddah-1`; substitute yours.
- IAM permissions to create: VCN + subnets, Object Storage buckets,
  PostgreSQL Database, Cache for Redis, Container Instances or OKE
  cluster, Vault, Load Balancer, Certificates.
- A domain (e.g. `app.your-domain.com`) with DNS you control.
- Accounts already created at:
  - **Anthropic** — API key with at least Tier 2 access (production
    workloads will saturate Tier 1 limits).
  - **OpenAI** — API key with embeddings access.
  - **Resend** — API key + a verified sending domain.
  - **Sentry** (optional) — project DSN.

---

## 1. Provision the data layer

### 1a. PostgreSQL with pgvector

The platform requires Postgres 14+ with the `pgvector` extension.
You have two options on OCI:

**Option A — OCI PostgreSQL Database (managed, preferred if it supports pgvector)**

1. Console → Databases → PostgreSQL → Create DB system.
2. Compartment: `whitehelmet-prod`. Engine version: 16.x (latest).
3. Shape: start with 2 OCPU / 16 GB RAM. Adjust based on KB size.
4. Storage: 200 GB minimum (KB documents + embeddings grow fast).
5. Networking: place in a private subnet of your VCN.
6. Set admin password — save to OCI Vault as `postgres-admin-password`.
7. After creation, connect with `psql` and run:
   ```sql
   CREATE EXTENSION IF NOT EXISTS vector;
   ```
   If that errors with "extension not available", use Option B.

**Option B — Self-host on a Compute VM (always works, more ops burden)**

1. Provision an OCI Compute VM (`VM.Standard.E4.Flex`, 4 OCPU / 32 GB RAM).
2. Attach a 500 GB block volume; mount at `/var/lib/postgresql`.
3. Install Docker + run:
   ```bash
   docker run -d --name pg \
     -v /var/lib/postgresql/data:/var/lib/postgresql/data \
     -e POSTGRES_PASSWORD=<strong-password> \
     -e POSTGRES_DB=whitehelmet \
     -e POSTGRES_USER=whitehelmet \
     -p 5432:5432 \
     --restart unless-stopped \
     pgvector/pgvector:pg16
   ```
4. Restrict the VM's NSG to allow port 5432 only from the app subnet.
5. Set up `pg_basebackup` cron to OCI Object Storage for backups.

**Either way** — record the connection string. Format:
```
postgresql+psycopg://whitehelmet:<password>@<host>:5432/whitehelmet
```
Note the **`+psycopg`** prefix — SQLAlchemy 2.0 needs it.

### 1b. Redis

1. Console → Databases → OCI Cache → Create cluster.
2. Engine: Redis 7. Compartment: `whitehelmet-prod`.
3. Shape: smallest tier fits initially (~5 GB memory).
4. Networking: same private subnet as Postgres.
5. **Disable eviction** during provisioning (the prompt warns
   about cost — you want eviction policies based on TTL, not
   memory pressure, for queue workloads).
6. Record the connection string: `redis://<host>:6379/0`.

### 1c. Object storage

1. Console → Storage → Object Storage → Create bucket.
2. Name: `whitehelmet-prod`. Compartment: `whitehelmet-prod`.
3. Visibility: **Private**.
4. Default storage tier: Standard.
5. Add lifecycle policies as needed (e.g. auto-archive old uploads
   after 1 year). Not required at launch.
6. Generate an S3 Compatibility Customer Secret Key:
   - Identity → Users → your service-account user → Customer Secret Keys.
   - Name it `whitehelmet-app-s3`.
   - Save **Access Key** and **Secret Key** to OCI Vault.
7. The S3 endpoint URL is:
   ```
   https://<NAMESPACE>.compat.objectstorage.<REGION>.oraclecloud.com
   ```
   Find your namespace: `oci os ns get`.

### 1d. Vault

Console → Identity & Security → Vault → Create Vault. Then create
a Master Encryption Key (AES-256). Store every secret here:

- `auth-secret` — generate locally with
  `python -c "import secrets; print(secrets.token_urlsafe(48))"`
- `postgres-url` — full DATABASE_URL with password
- `redis-url`
- `anthropic-api-key`
- `openai-api-key`
- `s3-access-key-id`
- `s3-secret-access-key`
- `resend-api-key`
- `sentry-dsn`

---

## 2. Build the container images

From a CI runner (or your laptop the first time):

```bash
# Login to OCI Container Registry
docker login ocir.<REGION>.oci.oraclecloud.com \
  -u "<TENANCY_NAMESPACE>/<USERNAME>" \
  -p "<AUTH_TOKEN>"  # generate under Identity → Users → Auth Tokens

# Build
docker build \
  -t ocir.<REGION>.oci.oraclecloud.com/<NS>/whitehelmet-api:$(git rev-parse --short HEAD) \
  -f apps/api/Dockerfile .

docker build \
  --build-arg INTERNAL_API_URL=http://api.whitehelmet.svc.cluster.local:8000 \
  -t ocir.<REGION>.oci.oraclecloud.com/<NS>/whitehelmet-web:$(git rev-parse --short HEAD) \
  -f apps/web/Dockerfile .

# Push
docker push ocir.<REGION>.oci.oraclecloud.com/<NS>/whitehelmet-api:<TAG>
docker push ocir.<REGION>.oci.oraclecloud.com/<NS>/whitehelmet-web:<TAG>
```

> **Important**: `INTERNAL_API_URL` is **baked into the web image at
> build time** by Next.js. If you change where the api lives (different
> subnet, different DNS name), you have to rebuild the web image. There
> is no runtime override.

---

## 3. Deploy the application — pick your path

### Path A — OCI Container Instances (simplest, single-host)

For a single-region, single-host deployment. Easiest to set up,
hardest to scale. Good for early production with one customer.

1. Create one Container Instance with **all four containers**: api,
   worker, worker-fast, web. Use the [`docker-compose.prod.yml`](./docker-compose.prod.yml)
   as the source of truth — Container Instances accepts a similar
   declarative spec via the console or YAML.
2. Mount the OCI Vault secrets as env vars on each container.
3. Front the instance with an OCI Load Balancer:
   - Listener: HTTPS:443 with a Certificate Service cert for your domain.
   - Backend set: the container instance's web container on port 3000.
   - Health check: `GET /api/healthz` → expect 200.
4. Update DNS: `app.your-domain.com` A record → load balancer IP.

### Path B — OKE (Kubernetes, recommended for production)

For multi-replica, multi-region, or anything you'll scale beyond
one host.

1. Create an OKE cluster (Enhanced, 1.30+) with at least 2 nodes
   (`VM.Standard.E4.Flex`, 4 OCPU / 32 GB).
2. Translate `docker-compose.prod.yml` into Kubernetes manifests
   — one Deployment per service, one Service for `api`, one Ingress
   for `web` (404-routes everything not `/api/*` to web, leaves
   `/api/*` to the Next.js rewrite).
3. Inject secrets via the **OCI Vault Secrets Provider** for
   Kubernetes (CSI driver) — never put secrets in plain ConfigMaps
   or images.
4. Set `WORKER_MIN_PRIORITY=0` on the `worker` Deployment and
   `WORKER_MIN_PRIORITY=5` on the `worker-fast` Deployment. **Run at
   least 1 replica of each.** Add more `worker` replicas under
   ingestion load.
5. Front with an OCI Load Balancer (or the OCI native Ingress
   controller). HTTPS termination at the LB; cluster-internal
   traffic stays HTTP.
6. Update DNS as in Path A.

---

## 4. First-boot migrations

The api container's startup command in `docker-compose.prod.yml` runs:

```
python scripts/upgrade_db.py && exec uvicorn app.main:app --host :: --port 8000
```

`scripts/upgrade_db.py` detects whether the DB is fresh:

- **Fresh DB** (no `alembic_version` table): runs
  `Base.metadata.create_all` + `alembic stamp head`. Bypasses the
  historical migrations whose incremental replay no longer matches
  the regenerated `0001_initial_schema`.
- **Existing DB**: runs `alembic upgrade head` normally.

Watch the api container logs on first boot — you should see one of:

```
→ Fresh DB detected.
→ pgvector extension verified.
→ Running Base.metadata.create_all (current schema).
→ Stamping alembic to head.
→ DB bootstrapped.
```

or

```
→ Existing DB — running alembic upgrade head.
→ Migrations applied.
```

If the script errors with "extension 'vector' is not available", go
back to step 1a and switch to the self-hosted Postgres option.

---

## 5. Smoke test

1. `curl -i https://app.your-domain.com/api/healthz` → expect `200 OK`
   with `{"status":"ok"}`.
2. Open `https://app.your-domain.com` in a browser. The signup page
   should load.
3. Sign up the first user with a real email address — check that
   the verification email arrives from Resend.
4. Click the verify link → should land back on the dashboard.
5. Create a project, upload a small SBC document to the KB. Watch
   the worker logs — should see ingestion progress.
6. Upload a small design submission. Launch a review. The first
   review takes 2-5 min for a small submission. Watch worker-fast
   logs.

If all six steps pass, the platform is live.

---

## 6. Day-2 operations

### Logs

Stream container logs to OCI Logging — set `PYTHONUNBUFFERED=1` on
all Python services so logs flush in real time. The api emits
structured JSON logs by default; the workers emit human-readable
progress lines that are easy to grep.

### Backups

- **Postgres**: nightly `pg_dump --format=c` to OCI Object Storage,
  retain 30 days. Test the restore path quarterly.
- **Object storage**: enable cross-region replication on the bucket
  for DR. The bucket holds uploaded design PDFs which are
  irreplaceable from the customer's side.
- **Redis**: rebuildable, no backup needed.

### Scaling

- **More throughput on KB ingestion** → increase `worker` replicas.
  Each replica pulls from the same Postgres-backed queue, so this
  scales linearly until you saturate your Anthropic rate limit.
- **More throughput on reviews** → increase `worker-fast` replicas.
- **More HTTP load** → increase `api` and `web` replicas behind the
  load balancer.

### Secret rotation

- `AUTH_SECRET`: rotate every 90 days. **Rotating invalidates all
  in-flight sessions** — users have to log in again. Schedule for
  off-hours.
- `S3_*` keys: rotate every 90 days. Generate the new pair, deploy
  with both old and new available, then delete the old one after
  one full deploy cycle.
- LLM keys: rotate any time you suspect leakage. Anthropic and
  OpenAI both let you have multiple keys live at once for graceful
  rotation.

### Monitoring + alerts

- Sentry for app errors. Configure release tracking via your CI
  pipeline (sourcemap upload for the web app, source attribution
  for the Python services).
- OCI Monitoring alarms on:
  - Postgres CPU > 80% for 5 min
  - Redis memory > 80%
  - Object Storage bucket quota
  - LB 5xx rate > 1% for 5 min
  - Container Instance / OKE pod restart rate

---

## 7. Things that will surprise you

These are not bugs, they're chesterton fences. Don't change without
reading the linked code first.

1. **`scripts/upgrade_db.py` doesn't run `alembic upgrade head` on
   fresh DBs.** The historical migration `0001_initial_schema` was
   regenerated and DuplicateColumns later migrations. The bootstrap
   runs `create_all` + `stamp head` instead. See the docstring at
   the top of `apps/api/scripts/upgrade_db.py` for the full story.

2. **uvicorn binds on `::`, not `0.0.0.0`.** Some private networks
   (Fly's 6PN, dual-stack OCI subnets) only route IPv6 between
   containers. `::` accepts both v4 and v6 on Linux, so it's
   strictly a superset of `0.0.0.0`.

3. **`INTERNAL_API_URL` is baked at web-image build time.** Next.js
   evaluates `process.env.INTERNAL_API_URL` inside `next.config.js`
   when it generates the routes manifest, then never re-reads it.
   Runtime env changes don't affect rewrites.

4. **`worker` and `worker-fast` are the same image.** They differ
   only by `WORKER_MIN_PRIORITY` and what tasks they pick. Don't
   merge them — the priority lane is what keeps "Launch review"
   responsive when KB ingestion has the queue saturated.

5. **`AUTH_SECRET` empty = dev-stub mode.** The platform silently
   skips real auth when `AUTH_SECRET` is empty and uses
   `DEV_AUTH_EMAIL` as the implicit user. Make sure `AUTH_SECRET`
   is non-empty in every production deploy.

6. **`STORAGE_BACKEND` defaults to `local`.** Same shape — defaults
   to filesystem storage. Must explicitly set to `s3` in prod.

---

## 8. Who to ping

Owner of this codebase: Badr (b.g.almakky@gmail.com)

Issues you'll likely hit on first deploy:
- DNS / TLS cert issuance — those are pure OCI ops, ping your
  cloud team lead.
- pgvector availability on managed Postgres — switch to self-host
  per § 1a Option B.
- Anthropic rate limits during initial KB load — request Tier 3
  access from Anthropic; the form clears in a day or two.
