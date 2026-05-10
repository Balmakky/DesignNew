#!/usr/bin/env bash
# ----------------------------------------------------------------------
# Multi-user deploy — Phase A3 + A8 + A9 + C1.
#
# This is the slice that turns the platform from "single Owner" into
# "team-onboardable" — invite flow + member-management UI + audit log
# on key events + Owner-only UI gating on the home page.
#
# Backend:
#   apps/api/app/models.py             — Invite model (added)
#   apps/api/migrations/versions/0018_invites.py — invites table
#   apps/api/app/services/audit.py     — NEW audit log helper
#   apps/api/app/api/org.py            — NEW members + invites router
#   apps/api/app/api/auth.py           — audit signup/login
#   apps/api/app/main.py               — include org router
#
# Frontend (bind-mounted, hot reloads):
#   apps/web/src/lib/api.ts                          — org + invite API
#   apps/web/src/app/page.tsx                        — hide owner buttons
#   apps/web/src/app/settings/members/page.tsx       — NEW members page
#   apps/web/src/app/accept-invite/page.tsx          — NEW invite landing
#
# Usage:
#   ./deploy-multi-user.sh
# ----------------------------------------------------------------------
set -euo pipefail

cd "$(dirname "$0")"

echo "→ Copying multi-user files to api / worker / worker-fast"
FILES=(
  apps/api/app/models.py
  apps/api/migrations/versions/0018_invites.py
  apps/api/app/services/audit.py
  apps/api/app/api/org.py
  apps/api/app/api/auth.py
  apps/api/app/main.py
)
for svc in api worker worker-fast; do
  for f in "${FILES[@]}"; do
    docker compose cp "$f" "$svc:/app/$f"
  done
done

echo "→ Restarting api / worker / worker-fast"
docker compose restart api worker worker-fast

sleep 3

echo "→ Running alembic upgrade head (creates invites table)"
docker compose exec -T api alembic upgrade head

echo
echo "Done. New surfaces live:"
echo "  /settings/members              — Owner-only member + invite management"
echo "  /accept-invite?token=…         — recipient lands here from invite email"
echo
echo "API endpoints:"
echo "  GET    /api/org/members"
echo "  PATCH  /api/org/members/{id}"
echo "  DELETE /api/org/members/{id}"
echo "  GET    /api/org/invites        — pending only, owner-only"
echo "  POST   /api/org/invites        — send invite"
echo "  DELETE /api/org/invites/{id}   — revoke pending invite"
echo "  POST   /api/auth/accept-invite — consume token"
echo
echo "Audit events now firing on: user.signup, user.login, org.member.invited,"
echo "  org.member.invite_accepted, org.member.invite_revoked,"
echo "  org.member.role_changed, org.member.removed"
echo
echo "Test the flow locally:"
echo "  1. Sign in as Owner."
echo "  2. Open http://localhost:3000/settings/members"
echo "  3. Invite a teammate's email."
echo "  4. Grab the invite link from log-only email:"
echo "     docker compose logs api --tail=200 | grep -A 20 email:log-only"
echo "  5. Open the link in incognito; create the new account; should land"
echo "     on /home as a Member of your org."
echo "  6. Verify the Member can NOT see the '+ New project' button."
