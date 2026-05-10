# Session Handoff

Written at the end of a long Cowork session. Read this first when you
start a fresh chat — it carries over the working memory that doesn't
survive a new conversation.

**Where to point the next chat:** start with *"Read HANDOFF.md, then
continue with the reviewer redesign."*

---

## Platform state — what's live

You're running the platform locally via docker-compose at the repo
root. Stack: `postgres` (pgvector/pg16) + `redis` + `api` (FastAPI) +
`worker` + `worker-fast` (mixed-mode + foreground task lanes) + `web`
(Next.js 14, bind-mounted source for hot reload). All your data is in
the `pgdata` Docker volume; uploaded files are in `./storage/`.

Real auth is on (you signed up as Badr). The platform is in
production-shape from a code perspective: signup, email verify, org
invites, RBAC, audit log, R2/S3 storage adapter, Sentry hooks all
wired. We pivoted away from Fly.io deployment mid-session — see the
OCI handoff package below.

---

## What we built this session

### 1. OCI deployment handoff package — `deploy/oci/`
We tore down the Fly.io stack (was costing money, was hitting
networking quirks) and built a complete handoff for your internal dev
team to deploy on OCI.

Files:
- `deploy/oci/README.md` — entry point, read-order index
- `deploy/oci/ARCHITECTURE.md` — one-page system diagram + service
  responsibilities
- `deploy/oci/ENV_REFERENCE.md` — every env var, what it does,
  production value
- `deploy/oci/DEPLOYMENT_RUNBOOK.md` — step-by-step OCI provisioning
  (PostgreSQL with pgvector, Cache for Redis, Object Storage S3
  compat, Vault, Container Instances or OKE)
- `deploy/oci/docker-compose.prod.yml` — production-shaped compose,
  external Postgres/Redis/S3
- `deploy/oci/.env.example` — fill-in template

### 2. Unified AI assistant — slide-in side panel
Replaced three separate chat surfaces (the standalone `/assistant`
page, the KB Copilot panel on `/kb`, the per-submission Chat tab in
the reviewer) with one global side panel triggered by the sparkles
button in the top nav.

Files:
- `apps/web/src/components/GlobalAssistant.tsx` — provider + panel
- `apps/web/src/components/AssistantMarkdown.tsx` — markdown renderer
  + Sources strip + section-ref linking
- `apps/web/src/components/SidebarNav.tsx` — wired sparkles button
- `apps/web/src/app/layout.tsx` — provider wrapping
- `apps/web/src/app/assistant/page.tsx` — now a redirect that opens
  the panel
- `apps/web/src/app/kb/page.tsx` — KB Copilot rail removed
- `apps/web/src/app/submissions/[id]/review/page.tsx` — Chat tab
  removed

The panel auto-detects submission context from the URL and focuses
tools accordingly. Conversation persists across navigation. Markdown
renders with bold/lists/inline code. KB hits + lookup_code_section
results aggregate into a Sources strip with clickable PDF links.

### 3. KB Public + Private tiers
Backend: added `visibility` (`org` | `user`) + `created_by_user_id`
to `kb_folders`. Migration `0019_kb_visibility.py`. Update endpoints
gate by visibility (Owner-only writes for Public; creator-only writes
for Private). Frontend: two tabs at top of `/kb` (Public / My
Private). Private folder card gets a "Private" badge.

### 4. KB document editor — `/kb/documents/[id]/edit`
Side-by-side PDF (server-rendered as PNG) on the left, editable
chunks on the right. Yellow translucent bbox highlights with numbered
markers overlaid on the page image; bidirectional hover (right-column
chunk hover ↔ left-pane overlay highlight). Bboxes are computed
lazily by PyMuPDF text-search and cached to chunk metadata.

Endpoints:
- `GET /api/kb/versions/{id}/pages/{n}.png` — rendered page image
- `GET /api/kb/versions/{id}/pages/{n}/chunks` — chunks + bboxes
- `PATCH /api/kb/chunks/{id}` — auto-save curated chunk text +
  re-embed

Frontend:
- `apps/web/src/app/kb/documents/[id]/edit/page.tsx` — the editor
  with Preview/Code toggle and click-to-edit chunks

### 5. Members management
The `/settings/members` page existed but had no nav link and didn't
401-redirect. Added "Manage members" panel to `/settings`, fixed the
401 redirect, replaced stale "local dev mode" Auth panel copy.

### 6. KB upload 401 fix
Two compounding bugs:
1. `apps/web/src/app/kb/page.tsx` defaulted API base to
   `http://localhost:8000` (cross-port → cookies dropped)
2. `apps/web/src/lib/uploadQueue.ts` XHR didn't set
   `withCredentials = true`

Fixed both. Uploads now travel through the Next.js proxy with the
session cookie attached.

---

## Known issues / gotchas

### 🔴 Compose file may need to be re-applied
Mid-session your `docker-compose.yml` got accidentally overwritten
with a different project's compose (db/backend/frontend). I restored
it. **If your stack is acting up after a session break, verify
`docker compose config --services` shows postgres, redis, api,
worker, worker-fast, web.** If not, the compose file got swapped
again — restore from git or from an earlier snapshot.

### 🟡 API container may need a rebuild
The api / worker / worker-fast images don't bind-mount Python source
— they bake the code at build time. Several of this session's
changes (KB chunk PATCH, page rendering, page chunks-with-bbox, KB
visibility helpers, alembic 0019) require the image to be rebuilt:

```bash
docker compose up -d --build api worker worker-fast
docker compose exec api python scripts/upgrade_db.py   # apply migration
```

The web image is fine — `apps/web/src/`, `package.json`,
`next.config.js`, etc. are bind-mounted, so frontend changes
hot-reload automatically.

### 🟡 Bbox overlay is text-search-based, not capture-time
The KB editor's bbox highlights are computed by PyMuPDF
`page.search_for(chunk.text[:140])`. This works for most chunks but
fails when extraction normalized whitespace heavily, or for vision-
extracted chunks that have no textual provenance. Properly fixing
this means adding bbox capture during ingestion (~1-2 days of work)
and back-filling existing docs.

### 🟡 Resend API key is in chat history
The `re_EkaU4cRM_...` key you pasted earlier is in the conversation
transcript. **Rotate it at resend.com → API Keys when you get a
chance**, then `docker compose exec api ...` to set the new value
or update your `.env`.

### 🟡 R2 bucket still exists on Cloudflare
Free tier so it's not costing anything, but it's there from the Fly
attempt. Reuse for OCI deploy, or delete if you'd rather start fresh.

---

## Next priorities (in order)

### A. Reviewer page redesign (THE NEXT BIG TASK)

User feedback at the end of session: *"everything is so compact now i
feel like theres so much to see with so little space."* They shared a
reference design with a much cleaner three-column layout. The
reviewer page (`apps/web/src/app/submissions/[id]/review/page.tsx`,
1248 lines) needs a real redesign, not incremental tweaks.

**Reference design elements:**
- Three calm columns: issues left (~420px), design center (flex),
  comments+chat right (~340px). Each scrolls independently. Margins,
  not divider lines.
- Header: project title, "X files · Y findings", **Compliance Score
  with progress bar**, Export button, "Proceed to Register" CTA.
- Each finding card breathes — bigger padding, severity icon, title
  at 15px, status pill, structured body (Description / Rationale /
  Citations / Suggested Fix as distinct sections), Confirm / Reject
  as primary actions, "Generated by [Discipline] Agent" footer.
- Per-finding **compliance impact** ("-10 pts" pill) + confidence
  ("94%") on the same row.
- **Color-matched overlays on the design** — each issue's color
  (severity-derived) is shared between its issue card border, the
  numbered marker on the PDF, and the rectangle highlight. Hover
  either side to highlight the other (same pattern as the KB editor).
- Right column: Comments tab (anchored to the active issue — needs
  new `finding_comments` table) + AI Chat tab (dock the existing
  GlobalAssistant here when in this view, instead of slide-in).
- File tabs at the top of the design viewer with discipline tag and
  "X issues on this file" warning chip.

**Density tokens to apply platform-wide while we're at it:** base
text 14px (not 13), default panel padding p-4 (not p-3), section
gaps gap-5 (not gap-3). Other pages will inherit the breathing room.

**Estimate:** 4-6 hours focused work for items 1-5 (excluding the
finding_comments backend, which is its own ~3 hour project).

### B. Accuracy program — eval harness + gold set
Deferred this session. The user has no labeled ground-truth dataset
of what the "right" findings should be. To trust accuracy at all,
this needs to exist. Plan agreed:
1. Hand-label 5-10 reviewed submissions in `tests/fixtures/gold/`
2. Build `apps/api/scripts/run_eval.py` that runs the engine against
   them and produces precision / recall / citation accuracy per
   submission.
3. Diff against baseline after every prompt change. `make eval`
   becomes the gate before shipping.
4. In-product 👍/👎 + reason tags per finding, feeding back into the
   gold set.

User said "I don't have a gold set" — so step 1 needs them to do the
labeling work, or we build the labeling UI first.

### C. Other deferred items (from earlier task list)
- #126: Tighten synthesis prompt to require lookup_code_section
  before any §X.Y citation
- #127: Report renderer — prefer agent-verified citation over
  retrieval chunk
- #143: RFI Phase 1 typecheck + smoke + verify on a real review
- #157: Cloudflare DNS + TLS (deferred — going OCI instead)
- #163: Project detail — show only the viewing user's sessions
- #164: User profile + settings page
- #165: Per-submission share UI
- #166-168: External RFI portal, owner share links, SME invites
- #170: Admin oversight view across all sessions in a project
- #171: Cross-project "My work" view

---

## Files I edited this session (so you don't have to re-discover)

Backend:
- `apps/api/app/models.py` — added KbFolder.visibility +
  created_by_user_id
- `apps/api/app/schemas.py` — added KbChunkUpdate, visibility on
  KbFolderRead/Create
- `apps/api/app/api/kb.py` — RBAC helpers, visibility filtering,
  PATCH /chunks, GET /pages/{n}.png, GET /pages/{n}/chunks, lazy
  bbox computation
- `apps/api/migrations/versions/0019_kb_visibility.py` — new
  migration

Frontend:
- `apps/web/src/components/GlobalAssistant.tsx` — new (provider +
  panel)
- `apps/web/src/components/AssistantMarkdown.tsx` — new (markdown +
  sources)
- `apps/web/src/components/SidebarNav.tsx` — sparkles button wired,
  removed Assistant nav item
- `apps/web/src/components/AssistantToolResults.tsx` — added
  CodeSectionLookupResult renderer
- `apps/web/src/app/layout.tsx` — wrapped in GlobalAssistantProvider
- `apps/web/src/app/assistant/page.tsx` — redirect-only stub
- `apps/web/src/app/login/page.tsx` — Suspense boundary fix
- `apps/web/src/app/settings/page.tsx` — added Team panel + fixed
  stale Auth copy
- `apps/web/src/app/settings/members/page.tsx` — 401 redirect
- `apps/web/src/app/kb/page.tsx` — Public/Private tabs, removed
  Copilot rail, fixed API base default, polished folder cards,
  added Manage button on doc rows
- `apps/web/src/app/kb/documents/[id]/edit/page.tsx` — new (full
  side-by-side editor with bbox overlays)
- `apps/web/src/app/submissions/[id]/review/page.tsx` — removed
  Chat tab + AssistantPanel mount
- `apps/web/src/lib/api.ts` — added updateChunk, kbPageImage,
  kbPageChunks, visibility on folders(), withCredentials on uploads
- `apps/web/src/lib/uploadQueue.ts` — XHR withCredentials fix
- `apps/web/src/lib/types.ts` — visibility + created_by_user_id on
  KbFolder
- `apps/web/Dockerfile` — multi-stage production build (was dev-only)

Compose:
- `docker-compose.yml` — restored after accidental overwrite
- `fly/api/fly.toml`, `fly/web/fly.toml`, `fly/worker/fly.toml`,
  `fly/worker-fast/fly.toml` — Fly configs (deferred — using OCI
  instead, but kept for reference)

---

## How to resume in the next chat

1. Open a fresh Cowork conversation in this same project folder
2. Type something like:

   > Read HANDOFF.md. Then continue with the reviewer redesign — the
   > user wants the three-column layout from the reference image
   > (issues / design / comments+chat) with breathing room, color-
   > matched overlays, and per-finding compliance impact pills.
   > Start by reading
   > apps/web/src/app/submissions/[id]/review/page.tsx so you know
   > what you're refactoring.

3. The new chat will pick up the file state, the task list, and
   (via this doc) the why behind the work.

If you want to run the eval program instead of the redesign, swap the
prompt to:
> Read HANDOFF.md. Build the eval harness from priority B — start by
> reading apps/api/app/services/review_engine.py and proposing the
> gold-set schema.
