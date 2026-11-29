# syntax=docker/dockerfile:1.7
# onboardkit-web: Next.js 15 merchant app on :3000. Build context = repo root:
#   docker build -f apps/web/Dockerfile .
# Contract with the Frontend lane (docs/plan/coordination.md):
#   - apps/web/package.json + apps/web/pnpm-lock.yaml (pnpm 9.15.0), scripts: lint, typecheck, test, build
#   - next.config sets `output: "standalone"` (no outputFileTracingRoot override) so .next/standalone/server.js exists
#   - GET /healthz returns 200 without calling the api
#
# Base image pinned by tag AND digest in literal FROM lines so Dependabot (docker) can bump both.

# ---------------------------------------------------------------- base
FROM node:24-slim@sha256:873f586f3794f52281bd039bf02c048a0be08fde619338f9941bad1eb6b34530 AS base
ENV PNPM_HOME=/pnpm \
    PATH=/pnpm:${PATH} \
    NEXT_TELEMETRY_DISABLED=1
RUN npm install --global --ignore-scripts pnpm@9.15.0 && npm cache clean --force

# ---------------------------------------------------------------- deps (cached until the lockfile changes)
FROM base AS deps
WORKDIR /repo/apps/web
COPY apps/web/package.json apps/web/pnpm-lock.yaml ./
RUN --mount=type=cache,id=pnpm-store,target=/pnpm/store \
    pnpm config set store-dir /pnpm/store && pnpm install --frozen-lockfile

# ---------------------------------------------------------------- build
FROM base AS build
WORKDIR /repo
# The OpenAPI contract is the source for generated API types (openapi-typescript).
COPY packages/contracts/openapi.yaml packages/contracts/openapi.yaml
COPY apps/web apps/web
COPY --from=deps /repo/apps/web/node_modules apps/web/node_modules
WORKDIR /repo/apps/web
# The browser-visible API origin is NOT baked in: apps/web/src/lib/config.ts reads NEXT_PUBLIC_API_URL per request
# (computed key, so Next.js does not inline it). Set it at runtime (see the runtime stage / compose).
ENV NODE_ENV=production
RUN pnpm build && mkdir -p public

# ---------------------------------------------------------------- runtime
FROM node:24-slim@sha256:873f586f3794f52281bd039bf02c048a0be08fde619338f9941bad1eb6b34530 AS runtime
# Debian security fixes newer than the pinned digest, and drop the bundled npm/npx/corepack:
# the runtime only runs `node server.js`, and npm's vendored deps (undici, brace-expansion) fail the Trivy gate.
# Changes daily (images.yml), so the build cache never keeps an OS-package layer older than a day.
ARG OS_PATCH_DATE=unset
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack \
          /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000 \
    NEXT_PUBLIC_API_URL=http://localhost:8000
# The official node image ships the unprivileged `node` user (uid 1000).
COPY --from=build --chown=node:node /repo/apps/web/.next/standalone ./
COPY --from=build --chown=node:node /repo/apps/web/.next/static ./.next/static
COPY --from=build --chown=node:node /repo/apps/web/public ./public
USER node
EXPOSE 3000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=6 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:'+(process.env.PORT||3000)+'/healthz').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"]
CMD ["node", "server.js"]
