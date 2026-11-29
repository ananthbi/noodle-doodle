# syntax=docker/dockerfile:1.7
# onboardkit-fetcher: SSRF-hardened web fetcher on :8200, internal only (ADR-0003). Build context = repo root:
#   docker build -f services/fetcher/Dockerfile .
# No secrets except its own FETCHER_INTERNAL_SECRET (never the vault key), no DB, no vault. Fixture mode (FETCHER_FIXTURES) is local/test only.
#
# Base images are pinned by tag AND digest in literal FROM lines so Dependabot (docker) can bump both.

FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

# ---------------------------------------------------------------- builder
FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.12 \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src

# Layer 1: third-party dependencies only (cached until uv.lock or a member pyproject changes).
COPY pyproject.toml uv.lock ./
COPY packages/policy/pyproject.toml packages/policy/
COPY packages/core/pyproject.toml packages/core/
COPY packages/providers/pyproject.toml packages/providers/
COPY packages/agents/pyproject.toml packages/agents/
COPY services/api/pyproject.toml services/api/
COPY services/worker/pyproject.toml services/worker/
COPY services/vault/pyproject.toml services/vault/
COPY services/fetcher/pyproject.toml services/fetcher/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package onboardkit-fetcher

# Layer 2: the fetcher has no workspace dependencies.
COPY services/fetcher/src services/fetcher/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package onboardkit-fetcher

# ---------------------------------------------------------------- runtime
FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS runtime
# Pick up Debian security fixes newer than the pinned base digest (Trivy gate: fixed HIGH/CRITICAL).
# Changes daily (images.yml), so the build cache never keeps an OS-package layer older than a day.
ARG OS_PATCH_DATE=unset
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin app
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
# Synthetic offline fixtures. Served only when FETCHER_FIXTURES is set (ENV=local|test).
COPY reference-prototype/fixtures/sites.json /app/fixtures/sites.json
COPY --chmod=0555 infra/docker/healthcheck.py /app/infra/docker/healthcheck.py

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8200 \
    HEALTH_PATH=/healthz

USER 10001:10001
EXPOSE 8200
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=6 \
  CMD ["python", "/app/infra/docker/healthcheck.py"]
CMD ["python", "-m", "onboardkit_fetcher"]
