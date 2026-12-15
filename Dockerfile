# syntax=docker/dockerfile:1.7
# Top-level production image — bundles the React frontend into the
# FastAPI backend so a single container serves both API + UI on port
# 8000. Used by the `fly deploy` config in infra/fly/fly.toml.
#
# Multi-stage:
#   1. fe-build  — pnpm install + pnpm build → frontend/dist
#   2. py-build  — uv sync (deps) + copy app + bundle web_static
#   3. runtime   — slim runtime layer + tini

# ── 1. Frontend build ─────────────────────────────────────────────────
FROM node:20-bookworm-slim AS fe-build
WORKDIR /work
RUN corepack enable && corepack prepare pnpm@9.0.0 --activate

# Copy lockfile + package.json first for better layer caching.
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

COPY frontend/ ./
RUN pnpm build

# ── 2. Backend build (uv) ─────────────────────────────────────────────
FROM python:3.12-slim AS py-build
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_NO_PROGRESS=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir uv

WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock* ./
RUN uv sync --frozen --no-dev || uv sync --no-dev

COPY backend/app ./app
COPY backend/alembic.ini ./
COPY backend/alembic ./alembic

# Stage the prebuilt frontend bundle into app/web_static so the
# FastAPI catch-all route can serve it.
RUN rm -rf app/web_static && mkdir -p app/web_static
COPY --from=fe-build /work/dist/ ./app/web_static/

# ── 3. Runtime ────────────────────────────────────────────────────────
FROM python:3.12-slim AS runtime
ENV PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:${PATH}" \
    PORT=8000

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 ca-certificates tini \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -r -u 10001 -d /app trader \
    # /data is the named-volume mount point for persistent state
    # (SQLite DB, reports, backups — see deploy/docker-compose.yml).
    # Pre-create it owned by `trader` so a fresh named volume inherits
    # writable ownership on first mount.
    && mkdir -p /data && chown trader:trader /data

WORKDIR /app
COPY --from=py-build --chown=trader:trader /app /app

USER trader
EXPOSE 8000

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
