#!/usr/bin/env bash
# ----------------------------------------------------------------------
# Comprehensive deploy — runs every Phase A backend change in one shot.
#
# Replaces the layered deploy-rbac-phase-a.sh + deploy-phase-a-final.sh
# + deploy-multi-user.sh trio. Idempotent — safe to re-run any time
# after pulling a code update.
#
# Files copied:
#   Phase A1+A6+A7 — RBAC + auth re-enable
#     apps/api/app/core/roles.py
#     apps/api/app/services/auth.py
#     apps/api/app/services/sessions.py
#     apps/api/app/api/deps.py
#     apps/api/app/api/projects.py
#     apps/api/app/api/kb.py
#     apps/api/app/api/submissions.py
#     apps/api/app/api/rfis.py
#
#   Phase A4+A5 — email + verify/reset + tokens
#     apps/api/app/core/config.py
#     apps/api/app/services/email.py
#     apps/api/app/services/tokens.py
#
#   Phase A3+A8+A9 — invites + audit + member mgmt
#     apps/api/app/services/audit.py
#     apps/api/app/api/org.py
#
#   Touched by multiple phases (latest version):
#     apps/api/app/api/auth.py
#     apps/api/app/main.py
#     apps/api/app/models.py
#
#   Migrations:
#     0015_rfi.py
#     0016_rbac_owner_member.py
#     0017_user_email_verified.py
#     0018_invites.py
#
# Usage:
#   ./deploy-all.sh
# ----------------------------------------------------------------------
set -euo pipefail

cd "$(dirname "$0")"

FILES=(
  # Core + RBAC
  apps/api/app/core/roles.py
  apps/api/app/core/config.py
  apps/api/app/services/auth.py
  apps/api/app/services/sessions.py
  apps/api/app/services/email.py
  apps/api/app/services/tokens.py
  apps/api/app/services/audit.py
  apps/api/app/services/rfi_generator.py
  apps/api/app/services/rfi_export.py
  apps/api/app/api/deps.py
  apps/api/app/api/auth.py
  apps/api/app/api/projects.py
  apps/api/app/api/kb.py
  apps/api/app/api/submissions.py
  apps/api/app/api/rfis.py
  apps/api/app/api/org.py
  apps/api/app/main.py
  apps/api/app/models.py
  apps/api/app/schemas.py
  # Migrations
  apps/api/migrations/versions/0015_rfi.py
  apps/api/migrations/versions/0016_rbac_owner_member.py
  apps/api/migrations/versions/0017_user_email_verified.py
  apps/api/migrations/versions/0018_invites.py
)

echo "→ Copying ${#FILES[@]} files to api / worker / worker-fast"
for svc in api worker worker-fast; do
  for f in "${FILES[@]}"; do
    docker compose cp "$f" "$svc:/app/$f"
  done
done

echo "→ Restarting api / worker / worker-fast"
docker compose restart api worker worker-fast

echo "→ Waiting 4s for api"
sleep 4

echo "→ Running alembic upgrade head"
docker compose exec -T api alembic upgrade head

echo "→ Verifying api booted cleanly"
docker compose logs api --tail=10 | tail -10

echo
echo "Done. Verify with:"
echo "  docker compose exec api alembic current   # should print 0018_invites (head)"
echo "  docker compose logs api --tail=5          # should show 'Application startup complete'"
echo
echo "Then refresh the browser and hit /settings/members."
