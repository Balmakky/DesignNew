#!/usr/bin/env bash
# ─── WhiteHelmet AI Design Analysis — Demo bootstrap ────────────────────
#
# Run this on a fresh Ubuntu 22.04+ VPS as root or via sudo. It:
#   1. installs Docker if not present
#   2. validates the .env file
#   3. brings the stack up in iteration mode (docker-compose.demo-iter.yml)
#   4. runs migrations
#   5. seeds the demo state
#   6. prints the live URL + credentials
#
# After you've ironed out any iteration tweaks, switch to demo-prod via:
#   ./deploy.sh switch-prod
# ────────────────────────────────────────────────────────────────────────

set -euo pipefail

REPO_ROOT="${REPO_ROOT:-/opt/whitehelmet}"
DEMO_DIR="${REPO_ROOT}/deploy/demo"
ENV_FILE="${REPO_ROOT}/.env"

cmd="${1:-up}"

# ─── helpers ────────────────────────────────────────────────────────────

log() { printf "\033[36m[demo]\033[0m %s\n" "$*"; }
err() { printf "\033[31m[demo]\033[0m %s\n" "$*" >&2; }

ensure_docker() {
  if command -v docker >/dev/null 2>&1; then
    return 0
  fi
  log "Installing Docker (this is the only one-time install step) …"
  curl -fsSL https://get.docker.com | sh
  systemctl enable --now docker
  usermod -aG docker "${SUDO_USER:-$USER}" || true
}

ensure_env() {
  if [[ ! -f "${ENV_FILE}" ]]; then
    err ".env not found at ${ENV_FILE}"
    err "Copy ${DEMO_DIR}/.env.demo.example to ${ENV_FILE} and fill in every blank, then re-run."
    exit 2
  fi

  # Pull the things we'll print + validate.
  set -a
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
  set +a

  for v in DOMAIN DB_PASSWORD AUTH_SECRET ANTHROPIC_API_KEY GEMINI_API_KEY OPENAI_API_KEY DEMO_OWNER_EMAIL DEMO_OWNER_PASSWORD; do
    if [[ -z "${!v:-}" ]]; then
      err "Missing required env var: ${v}"
      err "Edit ${ENV_FILE} and re-run."
      exit 2
    fi
  done
}

generate_secrets() {
  # Idempotent — only prints commands; doesn't write the file.
  cat <<EOF

If you need to generate the secrets, on this box run:

  AUTH_SECRET=\$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')
  DB_PASSWORD=\$(openssl rand -hex 24)

Then paste them into ${ENV_FILE}.

EOF
}

# ─── commands ───────────────────────────────────────────────────────────

cmd_up() {
  ensure_docker
  ensure_env

  log "Bringing the stack up in iteration mode …"
  cd "${DEMO_DIR}"
  docker compose --env-file "${ENV_FILE}" -f docker-compose.demo-iter.yml up -d --build

  log "Waiting for the api to be ready …"
  for i in $(seq 1 60); do
    if docker compose --env-file "${ENV_FILE}" -f docker-compose.demo-iter.yml exec -T api curl -fsS http://localhost:8000/api/health >/dev/null 2>&1; then
      log "  api is healthy"
      break
    fi
    sleep 2
    if [[ "${i}" == "60" ]]; then
      err "api didn't become healthy after 120s; check 'docker compose logs api'"
      exit 3
    fi
  done

  log "Running database migrations …"
  docker compose --env-file "${ENV_FILE}" -f docker-compose.demo-iter.yml exec -T api python scripts/upgrade_db.py

  log "Seeding the demo state …"
  docker compose --env-file "${ENV_FILE}" -f docker-compose.demo-iter.yml exec -T api python /app/deploy/demo/seed_demo.py

  cat <<EOF

────────────────────────────────────────────────────────────────────
  Demo is live.

  URL:       https://${DOMAIN}
  Owner:     ${DEMO_OWNER_EMAIL} / (see your .env: DEMO_OWNER_PASSWORD)

  Logs:      docker compose -f ${DEMO_DIR}/docker-compose.demo-iter.yml logs -f
  Iterate:   git pull && (FE: instant) (BE: docker compose ... up -d --build api worker worker-fast)
  Cut over:  ${0} switch-prod  (run ~30 min before the actual demo)
  Stop:      docker compose -f ${DEMO_DIR}/docker-compose.demo-iter.yml down
────────────────────────────────────────────────────────────────────

Caddy is provisioning a Let's Encrypt cert for ${DOMAIN}. The first
HTTPS request may take ~30 seconds while the cert issues. Subsequent
requests are instant.

EOF
}

cmd_switch_prod() {
  ensure_env
  log "Tearing down iter stack …"
  cd "${DEMO_DIR}"
  docker compose --env-file "${ENV_FILE}" -f docker-compose.demo-iter.yml down

  log "Building production frontend (this takes ~2 minutes) …"
  docker compose --env-file "${ENV_FILE}" -f docker-compose.demo-prod.yml build web

  log "Bringing prod stack up …"
  docker compose --env-file "${ENV_FILE}" -f docker-compose.demo-prod.yml up -d

  log "Demo is now running in prod mode at https://${DOMAIN}"
}

cmd_logs() {
  cd "${DEMO_DIR}"
  if docker compose -f docker-compose.demo-prod.yml ps -q 2>/dev/null | grep -q .; then
    docker compose --env-file "${ENV_FILE}" -f docker-compose.demo-prod.yml logs -f
  else
    docker compose --env-file "${ENV_FILE}" -f docker-compose.demo-iter.yml logs -f
  fi
}

cmd_reseed() {
  ensure_env
  cd "${DEMO_DIR}"
  if docker compose -f docker-compose.demo-prod.yml ps -q api 2>/dev/null | grep -q .; then
    docker compose --env-file "${ENV_FILE}" -f docker-compose.demo-prod.yml exec -T api python /app/deploy/demo/seed_demo.py
  else
    docker compose --env-file "${ENV_FILE}" -f docker-compose.demo-iter.yml exec -T api python /app/deploy/demo/seed_demo.py
  fi
}

cmd_help() {
  cat <<EOF
Usage: ${0} <command>

Commands:
  up            Bring up the iteration stack (default; safe to re-run)
  switch-prod   Cut over to the production-built frontend (run pre-demo)
  logs          Tail the active stack
  reseed        Re-run the demo seed (idempotent — won't duplicate findings)
  generate      Print commands for generating AUTH_SECRET / DB_PASSWORD
  help          Show this message
EOF
}

case "${cmd}" in
  up) cmd_up ;;
  switch-prod) cmd_switch_prod ;;
  logs) cmd_logs ;;
  reseed) cmd_reseed ;;
  generate) generate_secrets ;;
  help|-h|--help) cmd_help ;;
  *) cmd_help; exit 1 ;;
esac
