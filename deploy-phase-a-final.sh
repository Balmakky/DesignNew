#!/usr/bin/env bash
# ----------------------------------------------------------------------
# Phase A4 + A5 + B7 deploy — email infra + verification + reset + Sentry.
#
# Backend (cp into running containers):
#   1. apps/api/app/core/config.py                — RESEND_API_KEY + SENTRY_DSN
#   2. apps/api/app/services/email.py             — EmailService (NEW)
#   3. apps/api/app/services/tokens.py            — signed token helpers (NEW)
#   4. apps/api/app/api/auth.py                   — verify + reset endpoints
#   5. apps/api/app/main.py                       — Sentry init + /healthz
#   6. apps/api/app/models.py                     — User.email_verified_at
#   7. apps/api/migrations/versions/0017_user_email_verified.py
#   8. pyproject.toml                             — sentry-sdk dep
#
# Frontend (bind-mounted, hot-reloaded):
#   9. apps/web/src/lib/api.ts                    — verify/reset/forgot
#  10. apps/web/src/app/verify/page.tsx           — landing for verify link
#  11. apps/web/src/app/forgot-password/page.tsx  — request reset
#  12. apps/web/src/app/reset/page.tsx            — pick new password
#
# This deploy keeps real auth OFF (no AUTH_SECRET in compose). To
# exercise signup + verify + reset locally, set AUTH_SECRET in your
# .env and add it to docker-compose.yml's api service env block.
#
# Usage:
#   ./deploy-phase-a-final.sh
# ----------------------------------------------------------------------
set -euo pipefail

cd "$(dirname "$0")"

echo "→ Copying email + auth files to api / worker / worker-fast"
PHASE_FILES=(
  apps/api/app/core/config.py
  apps/api/app/services/email.py
  apps/api/app/services/tokens.py
  apps/api/app/api/auth.py
  apps/api/app/main.py
  apps/api/app/models.py
  apps/api/migrations/versions/0017_user_email_verified.py
)
for svc in api worker worker-fast; do
  for f in "${PHASE_FILES[@]}"; do
    docker compose cp "$f" "$svc:/app/$f"
  done
done

echo "→ Restarting api / worker / worker-fast"
docker compose restart api worker worker-fast

sleep 3

echo "→ Running alembic upgrade head"
docker compose exec -T api alembic upgrade head

echo
echo "Done. New endpoints live:"
echo "  POST /api/auth/verify-email           — consume verify token"
echo "  POST /api/auth/resend-verification    — re-send verify mail"
echo "  POST /api/auth/forgot-password        — request reset"
echo "  POST /api/auth/reset-password         — consume reset + auto-login"
echo
echo "New frontend routes:"
echo "  /verify           — verify link landing"
echo "  /forgot-password  — request reset"
echo "  /reset            — pick new password"
echo
echo "Email service is in 'log only' mode while RESEND_API_KEY is empty."
echo "Verify links + reset links print to: docker compose logs api"
echo "  grep '[email:log-only]'"
echo
echo "To exercise real auth locally:"
echo "  1. Generate AUTH_SECRET: python -c \"import secrets; print(secrets.token_hex(32))\""
echo "  2. Add to .env: AUTH_SECRET=<value>"
echo "  3. docker compose restart api worker worker-fast"
echo "  4. Open http://localhost:3000/signup"
