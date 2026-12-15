#!/usr/bin/env bash
# TRA Trading — VM-side deploy helper (P.55).
#
# Run this ON THE CLOUD VM from the repo's deploy/ directory:
#   cd trading-bot/deploy && bash deploy.sh
#
# Idempotent: safe to re-run for updates (git pull && bash deploy.sh).

set -euo pipefail
cd "$(dirname "$0")"

# ── 1. Docker present? ───────────────────────────────────────────────
if ! command -v docker >/dev/null 2>&1; then
    echo "Docker is not installed."
    read -r -p "Install Docker now via get.docker.com? [y/N] " yn
    case "$yn" in
        [Yy]*)
            curl -fsSL https://get.docker.com | sh
            ;;
        *)
            echo "Install Docker manually, then re-run this script."
            exit 1
            ;;
    esac
fi

if ! docker compose version >/dev/null 2>&1; then
    echo "The 'docker compose' plugin is missing (Docker too old?)." >&2
    echo "Install docker-compose-plugin, then re-run." >&2
    exit 1
fi

# ── 2. .env present + filled? ────────────────────────────────────────
if [ ! -f .env ]; then
    cp .env.example .env
    chmod 600 .env
    echo ""
    echo "Created deploy/.env from the template."
    echo "EDIT IT NOW (nano .env) — at minimum set:"
    echo "  DOMAIN                  (your DNS name pointing at this VM)"
    echo "  TRA_DASHBOARD_PASSWORD  (long random passphrase)"
    echo "Then re-run: bash deploy.sh"
    exit 1
fi

if grep -q "change-me-to-a-long-random-passphrase" .env; then
    echo "deploy/.env still has the placeholder TRA_DASHBOARD_PASSWORD." >&2
    echo "Set a real passphrase before exposing this to the internet." >&2
    exit 1
fi

# ── 3. Build + start ─────────────────────────────────────────────────
docker compose up -d --build

# ── 4. Report ────────────────────────────────────────────────────────
DOMAIN="$(grep -E '^DOMAIN=' .env | head -n1 | cut -d= -f2-)"
echo ""
echo "Started. Useful commands:"
echo "  docker compose ps                # container status"
echo "  docker compose logs -f app      # app logs"
echo "  docker compose logs -f caddy    # TLS/proxy logs"
echo ""
echo "Health (inside the network):"
echo "  docker compose exec app python -c \"import urllib.request;print(urllib.request.urlopen('http://localhost:8000/api/health').status)\""
echo ""
echo "Dashboard: https://${DOMAIN}/  (login with TRA_DASHBOARD_PASSWORD)"
echo "First TLS certificate can take ~30s after DNS resolves."
