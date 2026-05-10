# Demo Deploy Runbook

**Audience:** the operator deploying tonight for tomorrow's client demo.
**Time required:** 45-90 minutes end to end.
**Prerequisites:** a credit card for the VPS, a free DuckDNS account, your existing `.env` API keys.

This runbook is intentionally step-by-step. If a step doesn't look like it worked, *don't proceed* — re-read the previous step and check the failure mode.

---

## 1. Provision the VPS (10 minutes)

You can use any provider. Two recommended:

**Hetzner Cloud** — cheapest for the spec we need.
- Account: https://hetzner.cloud (sign up if you don't have one)
- Click **"+ Add Server"** → Location: **Falkenstein** (DE) or **Ashburn** (US-East)
- Image: **Ubuntu 22.04**
- Type: **CX31** (4 vCPU / 8GB RAM / 80GB) — about €8/month
- Network: **Public IPv4** ✓
- SSH key: paste your existing key, or create a new one
- Click **Create & Buy now**

**DigitalOcean** — slightly more expensive, simpler UI.
- Create a Droplet → **Basic / Premium AMD** / 8GB RAM / 4 vCPU / 160GB SSD (~$48/month)
- Image: Ubuntu 22.04
- SSH key: yours
- Region: closest to your audience

Note the public IPv4 address — you'll need it in the next step. Call it `<VPS_IP>` from now on.

## 2. Set up the free demo domain (5 minutes)

We'll use **DuckDNS** because it's free, instant, and Let's Encrypt verifies it without DNS-provider plugins.

1. Go to https://www.duckdns.org and sign in with GitHub or Google.
2. Pick a subdomain — e.g. `whitehelmet-ai`. Type it into the input and click **add domain**.
3. The page will show your subdomain (`whitehelmet-ai.duckdns.org`) with a **current ip** field.
4. Paste your `<VPS_IP>` into that field and click **update ip**.

Verify it resolves:

```bash
ping whitehelmet-ai.duckdns.org
# should show your VPS_IP
```

(Skip the actual ping; just confirm the IP looks right in DuckDNS.)

Your demo URL is now `https://whitehelmet-ai.duckdns.org`. Save the DuckDNS account password — you may want to update the IP again later.

## 3. SSH into the VPS and clone the repo (5 minutes)

```bash
ssh root@<VPS_IP>
# or: ssh ubuntu@<VPS_IP>  if your provider doesn't give root by default
```

On the box:

```bash
# Open port 80/443 for Caddy
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable

# Clone the repo. Replace the URL with the GitLab one if you've pushed
# there already; for tonight, you can also push your local working copy
# via scp or rsync — see the alternative below.
mkdir -p /opt
cd /opt
git clone https://gitlab.com/whitehelmetxyz/wh-new-products/ai-design-analysis-v2.git whitehelmet
cd whitehelmet
```

**Alternative if the GitLab repo isn't pushed yet:** from your laptop:

```bash
# from ~/Documents/New project on your Mac
rsync -av --exclude=node_modules --exclude=.next --exclude=.venv --exclude=__pycache__ \
      --exclude=storage --exclude=.git \
      ./ root@<VPS_IP>:/opt/whitehelmet/
```

## 4. Create the .env file (10 minutes)

Still on the VPS:

```bash
cd /opt/whitehelmet
cp deploy/demo/.env.demo.example .env
```

Generate the two secrets:

```bash
python3 -c 'import secrets; print("AUTH_SECRET="+secrets.token_urlsafe(48))'
echo "DB_PASSWORD=$(openssl rand -hex 24)"
```

Open `.env` in nano (`nano .env`) and fill in:

| Variable | Source |
|---|---|
| `DOMAIN` | your DuckDNS hostname, e.g. `whitehelmet-ai.duckdns.org` |
| `DB_PASSWORD` | the openssl output above |
| `AUTH_SECRET` | the python3 output above |
| `ANTHROPIC_API_KEY` | from your local `.env` |
| `GEMINI_API_KEY` | from your local `.env` |
| `OPENAI_API_KEY` | from your local `.env` |
| `DEMO_OWNER_EMAIL` | your demo email (e.g. `admin@whitehelmet.demo`) |
| `DEMO_OWNER_PASSWORD` | a strong password — write it down |
| `DEMO_MANAGER_EMAIL` | optional — your manager's email if seeding their account |
| `DEMO_MANAGER_PASSWORD` | optional — strong password for them |
| `DEMO_VIEWER_EMAIL` | optional — for client guest accounts |
| `DEMO_VIEWER_PASSWORD` | optional |

Optional: leave `STORAGE_BACKEND=local` for the demo. The local Docker volume holds uploaded files. If you want files to survive a VPS rebuild, set `STORAGE_BACKEND=s3` and fill in your existing R2 credentials.

Save and exit nano: `Ctrl+O`, `Enter`, `Ctrl+X`.

## 5. Run the deploy (15 minutes — most of it is `docker build`)

```bash
cd /opt/whitehelmet
bash deploy/demo/deploy.sh up
```

What happens:

1. Installs Docker (one-time on a fresh VPS, ~1 min).
2. Builds the api / worker / worker-fast images (~5 min on a CX31, ~8 min on slower hardware).
3. Starts everything via `docker-compose.demo-iter.yml`.
4. Waits up to 2 minutes for the api to report healthy.
5. Runs `python scripts/upgrade_db.py` (alembic migrations).
6. Runs `python deploy/demo/seed_demo.py` to populate the demo data.
7. Prints the URL + credentials.

## 6. First HTTPS request (30-60 seconds wait, then live)

Open `https://<your-duckdns>.duckdns.org` in your browser. The first load will pause for ~30 seconds while Caddy provisions a Let's Encrypt cert. Subsequent loads are instant.

Sign in with your `DEMO_OWNER_EMAIL` / `DEMO_OWNER_PASSWORD`. You should see two projects:

- **Burj Royale Tower** (BRT-2026-001) — pre-baked, click into Submission S-001 → Review → 12 findings populated, reviewer surface fully working.
- **Live Demo Project** (DEMO-LIVE) — empty. Use this during the actual demo to walk through upload + ingestion + review live.

## 7. Iterate (anytime tonight + tomorrow morning)

The default deploy runs **iteration mode** — frontend hot-reloads on `git pull`, backend rebuilds in ~2 minutes.

```bash
# from your laptop, push to whichever git remote you're using
git push origin <your-branch>

# on the VPS
cd /opt/whitehelmet
git pull
# FE changes are picked up automatically (next dev hot-reload)
# BE changes need:
docker compose --env-file .env -f deploy/demo/docker-compose.demo-iter.yml up -d --build api worker worker-fast
```

If you only edited frontend files, you don't need to do anything beyond `git pull` — the bind-mount + Next dev mode picks them up.

## 8. Cut over to production mode (~30 minutes before the demo)

```bash
cd /opt/whitehelmet
bash deploy/demo/deploy.sh switch-prod
```

This rebuilds the standalone Next.js bundle (~2 min) and switches the running stack from dev mode to prod mode. The URL stays the same; nobody on a public link sees any disruption longer than ~10 seconds.

Verify by reloading the URL — page loads should be visibly faster, no Next dev banner.

## 9. Demo day

- **URL:** `https://<your-duckdns>.duckdns.org`
- **Login:** `DEMO_OWNER_EMAIL` / `DEMO_OWNER_PASSWORD`
- **Demo flow recommendation:**
  1. Show **Burj Royale Tower** → Submission S-001 → Review. Walk through findings, expand a couple, show the design viewer with overlay markers, the AI Chat tab with quick prompts, the Coverage dashboard.
  2. Switch to **Live Demo Project** → upload a small (single-page) PDF, show the ingestion progress, run review, show the result. Pick a small file (≤ 5 pages) so ingestion finishes in 2-3 minutes.
  3. Show the **Knowledge Hub** — pre-baked KB folders, the test-retrieval playground, the upload modal asking Regulations vs Smart RAG.

## 10. After the demo

```bash
cd /opt/whitehelmet
docker compose --env-file .env -f deploy/demo/docker-compose.demo-prod.yml down
```

To delete the VPS entirely, do it from the provider's UI. Hetzner CX31 prorates by the hour, so a 24-hour demo costs about €0.30.

---

# Troubleshooting

## Caddy is stuck "issuing certificate"

```bash
docker compose --env-file .env -f deploy/demo/docker-compose.demo-iter.yml logs caddy
```

Look for `obtaining certificate`. If it's failing with `connection refused`, check `ufw status` — port 80 must be open. If Let's Encrypt is rate-limited, wait 5 minutes and try again (or use the staging acme issuer; see Caddy docs).

## "502 Bad Gateway" on first request

The api container may still be starting. Wait 30 seconds and reload. If it persists:

```bash
docker compose --env-file .env -f deploy/demo/docker-compose.demo-iter.yml logs api
```

Look for the FastAPI startup banner. If you see SQLAlchemy connection errors, the DB password may be mismatched between the `.env` and the postgres volume from a previous run — `docker compose down -v` to nuke the volume and try again.

## Sign-in fails with "Invalid credentials"

The seed script may have used a different password than the one in your `.env`. Re-run:

```bash
bash deploy/demo/deploy.sh reseed
```

The seed script is idempotent — re-running won't create duplicates, but **will** refresh the password to whatever is in `.env`.

## Live upload is slow / hangs

Gemini Pro is rate-limited per project. If you've burned a lot of quota during iteration, the live demo upload may stall on a vision call. Mitigations:

- Pick a small file (single page) — uses Gemini Flash only, not Pro.
- Pre-warm: do a test upload during the iteration period. Quota resets on a 1-min window.
- Fallback: skip the "live upload" portion of the demo and stick to walking through the pre-baked Burj Royale Tower review.

## I need to change the DuckDNS subdomain

Update `.env`'s `DOMAIN` field, then:

```bash
docker compose --env-file .env -f deploy/demo/docker-compose.demo-iter.yml down
docker compose --env-file .env -f deploy/demo/docker-compose.demo-iter.yml up -d
```

Caddy will issue a fresh cert for the new domain.

## Logs are noisy

```bash
bash deploy/demo/deploy.sh logs
```

Pipes through everything. Filter with `docker compose ... logs api` for just the backend, etc.

---

# What this deploy is NOT

- **Production-grade.** No Sentry monitoring, no log aggregation, no backups. If the VPS dies, the demo data is gone.
- **Multi-region.** Single VPS, single Postgres, single Redis. If Hetzner Falkenstein has an outage, the demo is down.
- **Secure beyond the basics.** Cookies are httpOnly + Secure + SameSite=Lax via Caddy's TLS, but there's no IP allowlisting. Don't share the URL on Twitter.
- **The eventual platform integration.** Keycloak / Authorization Service / RabbitMQ / OKE are all the production-shaped path, not this. This is purpose-built for the tomorrow demo.

For the production handoff, see `deploy/oci/` and the integration brief.
