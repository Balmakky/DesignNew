#!/usr/bin/env bash
# ----------------------------------------------------------------------
# RFI Phase 1 deploy.
#
# Backend (no bind-mount on api/worker, so files have to be cp'd in):
#   1. apps/api/app/models.py             — adds Rfi + RfiStatus
#   2. apps/api/app/schemas.py            — RfiRead / Generate / Update
#   3. apps/api/app/main.py               — registers rfis router
#   4. apps/api/app/api/rfis.py           — new router (generate/list/edit)
#   5. apps/api/app/services/rfi_generator.py — LLM rewrite pass
#   6. apps/api/app/services/rfi_export.py    — Procore-importable CSV
#   7. apps/api/migrations/versions/0015_rfi.py — Alembic migration
#
# Frontend (bind-mounted, hot-reloaded on tab refresh):
#   8. apps/web/src/lib/types.ts          — Rfi / RfiStatus types
#   9. apps/web/src/lib/api.ts            — generateRfis / list / update
#  10. apps/web/src/components/SubmissionTabs.tsx — RFI tab
#  11. apps/web/src/app/submissions/[id]/rfis/page.tsx — RFI page
#
# Usage:
#   ./deploy-rfi-phase1.sh
# ----------------------------------------------------------------------
set -euo pipefail

cd "$(dirname "$0")"

echo "→ Copying RFI backend files to api / worker / worker-fast"
RFI_FILES=(
  apps/api/app/models.py
  apps/api/app/schemas.py
  apps/api/app/main.py
  apps/api/app/api/rfis.py
  apps/api/app/services/rfi_generator.py
  apps/api/app/services/rfi_export.py
  apps/api/migrations/versions/0015_rfi.py
)
for svc in api worker worker-fast; do
  for f in "${RFI_FILES[@]}"; do
    docker compose cp "$f" "$svc:/app/$f"
  done
done

echo "→ Restarting api / worker / worker-fast to pick up the new modules"
docker compose restart api worker worker-fast

echo "→ Waiting 3s for api to come back up"
sleep 3

echo "→ Running alembic upgrade head (creates the rfis table)"
docker compose exec -T api alembic upgrade head

echo
echo "Done. Hit a submission's new RFI tab to verify."
echo "If anything 500s, tail the logs:"
echo "  docker compose logs -f api worker worker-fast"
