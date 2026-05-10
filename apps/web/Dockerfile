# ── WhiteHelmet web — multi-stage Next.js production build ────────────
# Stage 1 (deps): install npm deps with the lockfile pinned.
# Stage 2 (builder): copy source and run `next build`. With
#   `output: "standalone"` in next.config.js, this produces a
#   self-contained server at .next/standalone/server.js plus a slim
#   node_modules tree (only what's actually imported).
# Stage 3 (runner): minimal image with just the standalone output and
#   .next/static. Runs as `node` (non-root). Listens on $PORT (3000).
#
# The Fly.io fly.toml uses `node server.js` as the process command —
# that resolves to /app/server.js inside this image.
# ──────────────────────────────────────────────────────────────────────

# ---- deps ----
FROM node:20-alpine AS deps
WORKDIR /app
COPY apps/web/package.json apps/web/package-lock.json* ./
RUN npm ci || npm install

# ---- builder ----
FROM node:20-alpine AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY apps/web/ ./
ENV NEXT_TELEMETRY_DISABLED=1

# next.config.js evaluates `process.env.INTERNAL_API_URL` at build time
# and bakes the resulting destination into the routes manifest — runtime
# env changes can't override it. So we set it here for production builds.
# Override at build time (e.g. for staging) with:
#   --build-arg INTERNAL_API_URL=http://wh-bm-api-staging.internal:8000
ARG INTERNAL_API_URL=http://wh-bm-api.internal:8000
ENV INTERNAL_API_URL=${INTERNAL_API_URL}

RUN npm run build

# ---- runner ----
FROM node:20-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1
ENV PORT=3000
ENV HOSTNAME=0.0.0.0

# Copy the standalone server (includes a trimmed node_modules) and the
# static assets the server expects to serve from .next/static.
COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static

EXPOSE 3000
CMD ["node", "server.js"]
