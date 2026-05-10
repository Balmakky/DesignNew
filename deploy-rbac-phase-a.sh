#!/usr/bin/env bash
# ----------------------------------------------------------------------
# Phase A1 + A6 + A7 deploy — real auth re-enabled + Owner/Member RBAC.
#
# Backend (cp into running containers since api/worker have no bind mount):
#   1. apps/api/app/core/roles.py                      — Owner/Member constants
#   2. apps/api/app/services/auth.py                   — AuthContext.role
#   3. apps/api/app/services/sessions.py               — signup → ROLE_OWNER
#   4. apps/api/app/api/deps.py                        — current_auth + require_owner
#   5. apps/api/app/api/auth.py                        — /me returns role
#   6. apps/api/app/api/projects.py                    — mutations require_owner
#   7. apps/api/app/api/kb.py                          — write paths require_owner
#   8. apps/api/app/api/submissions.py                 — created_by_id + RBAC
#   9. apps/api/app/api/rfis.py                        — RBAC propagated
#  10. apps/api/app/models.py                          — Submission.created_by_id
#  11. apps/api/migrations/versions/0016_rbac_owner_member.py — migration
#
# Frontend (bind-mounted, hot-reloaded on tab refresh):
#  12. apps/web/src/lib/api.ts                         — CurrentUser.role
#
# After this script the platform still runs in dev-stub mode (no
# AUTH_SECRET). To flip on real auth in production, set AUTH_SECRET in
# the deployment env — see fly.toml secrets in #153 / Phase B1.
#
# Usage:
#   ./deploy-rbac-phase-a.sh
# ----------------------------------------------------------------------
set -euo pipefail

cd "$(dirname "$0")"

echo "→ Copying RBAC files to api / worker / worker-fast"
RBAC_FILES=(
  apps/api/app/core/roles.py
  apps/api/app/services/auth.py
  apps/api/app/services/sessions.py
  apps/api/app/api/deps.py
  apps/api/app/api/auth.py
  apps/api/app/api/projects.py
  apps/api/app/api/kb.py
  apps/api/app/api/submissions.py
  apps/api/app/api/rfis.py
  apps/api/app/models.py
  apps/api/migrations/versions/0016_rbac_owner_member.py
)
for svc in api worker worker-fast; do
  for f in "${RBAC_FILES[@]}"; do
    docker compose cp "$f" "$svc:/app/$f"
  done
done

echo "→ Restarting api / worker / worker-fast"
docker compose restart api worker worker-fast

echo "→ Waiting 3s for api"
sleep 3

echo "→ Running alembic upgrade head"
docker compose exec -T api alembic upgrade head

echo
echo "Done. RBAC enforcement is now live:"
echo "  - Project create / edit / delete require Owner role"
echo "  - KB folder + document writes require Owner role"
echo "  - Submissions are user-private (creator + Owner can read)"
echo "  - Existing 'admin' memberships migrated to 'owner'"
echo "  - Existing submissions backfilled to org's earliest Owner"
echo
echo "Dev-mode is unchanged — local users still auto-bootstrap as Owner."
echo "To flip on real auth: set AUTH_SECRET in env, then re-deploy."
