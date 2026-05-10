#!/usr/bin/env bash
# ----------------------------------------------------------------------
# Task #137 — three-fix deploy.
#
# Backend:
#   1. apps/api/app/services/review_engine.py
#      → _CODE_RELEVANT_TOPICS filter on observation seeds (drops
#        off-topic procurement/page-count findings)
#   2. apps/api/app/services/context_extractor.py
#      → _backfill_par_from_observations + _PAR_FROM_OBSERVATION_MAP
#        (fills empty PAR fields from project_observer's project_facts)
#
# Frontend (bind-mounted, hot-reloaded on tab refresh):
#   3. apps/web/src/lib/time.ts (new)
#      → parseServerTime() — appends Z to tz-less ISO strings, fixes
#        the "212m elapsed" bug for users in non-UTC timezones
#   4. apps/web/src/components/AgentProgressTimeline.tsx
#      → uses parseServerTime, freezes elapsed on completion, robust
#        stage matching, "Updated Xs ago" liveness chip, shimmer overlay
#   5. apps/web/tailwind.config.ts → progress-sheen keyframe
#   6. apps/web/src/app/submissions/[id]/review/page.tsx
#      → polling effect deps scoped to inFlight, visibility refresh
#
# Usage:
#   ./deploy-task-137.sh
# ----------------------------------------------------------------------
set -euo pipefail

cd "$(dirname "$0")"

echo "→ Copying review_engine.py to api / worker / worker-fast"
for svc in api worker worker-fast; do
  docker compose cp \
    apps/api/app/services/review_engine.py \
    "$svc:/app/apps/api/app/services/review_engine.py"
done

echo "→ Copying context_extractor.py to api / worker / worker-fast"
for svc in api worker worker-fast; do
  docker compose cp \
    apps/api/app/services/context_extractor.py \
    "$svc:/app/apps/api/app/services/context_extractor.py"
done

echo "→ Copying project_observer.py to api / worker / worker-fast"
for svc in api worker worker-fast; do
  docker compose cp \
    apps/api/app/services/project_observer.py \
    "$svc:/app/apps/api/app/services/project_observer.py"
done

echo "→ Copying assistant_tools.py + assistant.py + submissions.py (Phase-1 chat tools)"
for svc in api worker worker-fast; do
  docker compose cp \
    apps/api/app/services/assistant_tools.py \
    "$svc:/app/apps/api/app/services/assistant_tools.py"
done
# assistant.py + submissions.py only matter on the api container, but
# copy to all so they don't drift across containers.
for svc in api worker worker-fast; do
  docker compose cp \
    apps/api/app/api/assistant.py \
    "$svc:/app/apps/api/app/api/assistant.py"
  docker compose cp \
    apps/api/app/api/submissions.py \
    "$svc:/app/apps/api/app/api/submissions.py"
done

echo "→ Copying llm.py (full tool result content sent to UI — fixes raw JSON in chat)"
for svc in api worker worker-fast; do
  docker compose cp \
    apps/api/app/services/llm.py \
    "$svc:/app/apps/api/app/services/llm.py"
done

echo "→ Copying schemas.py (ChatRequest now accepts thread_id for multi-thread chat)"
for svc in api worker worker-fast; do
  docker compose cp \
    apps/api/app/schemas.py \
    "$svc:/app/apps/api/app/schemas.py"
done

echo "→ Copying applicability_verifier.py (writes §A header keys into additional_facts)"
for svc in api worker worker-fast; do
  docker compose cp \
    apps/api/app/services/applicability_verifier.py \
    "$svc:/app/apps/api/app/services/applicability_verifier.py"
done

echo "→ Restarting backend services to pick up the new modules"
docker compose restart api worker worker-fast

echo "→ Restarting web (bind-mounted, but tailwind config change wants a"
echo "  fresh PostCSS pass to register the progress-sheen keyframe)"
docker compose restart web

echo
echo "Done. Tail logs to confirm:"
echo "  docker compose logs -f api worker worker-fast"
echo
echo "Smoke-test the frontend by opening a submission's review page —"
echo "the elapsed counter should now read accurately, and you should see"
echo "an 'Updated Xs ago' chip with a green pulsing dot."
