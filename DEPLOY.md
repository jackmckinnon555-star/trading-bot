# Deploy — quick reference

Four deploy targets, in order of "lowest effort".

## 1. Local dev (default)

```
make dev
# → backend on http://localhost:8000  ·  frontend on http://localhost:5173
```

Two processes; the Vite dev server proxies `/api` and `/ws` to the
backend. Hot reload on both sides. **Default DEMO mode** when no
Alpaca creds are configured.

**The origin guard.** The app refuses (403) a state-changing `/api`
request that a browser marks as coming from another web site; the 403 says
why. The Vite dev proxy gives a request from its own page the backend's
origin (and leaves any other page's origin as it is), so the dev UI on
localhost works on whatever port Vite picks. The dev origins
`localhost:5173` and `127.0.0.1:5173` are also on `CORS_ORIGINS` when the
backend runs from source, for a UI that calls it directly. The installed app
trusts no dev origin unless the `CORS_ORIGINS` environment variable is
set (a value in a `.env` file does not count for the installed app). Every response also forbids framing by
another site (`X-Frame-Options: SAMEORIGIN`, `frame-ancestors 'self'`).

## 2. Single-binary desktop (PyInstaller)

Local build:

```
cd frontend && pnpm install && pnpm build
cp -R frontend/dist/* backend/app/web_static/
cd backend && uv sync --all-extras
cd backend && uv run pyinstaller tra_trading.spec --clean --noconfirm
# → backend/dist/TraTrading{.exe}
```

CI build (every git tag `v*`):

- `.github/workflows/release-build.yml` runs the same sequence on
  `windows-latest` + `macos-latest` + `ubuntu-latest` runners and
  attaches binaries to a GitHub Release.
- Manual: Actions tab → "Release build (PyInstaller)" → Run workflow.

The single-file binary serves both API + UI on port 8000 against the
user's local SQLite DB at `<user_data_dir>/data/trading.db`.

## 3. Cloud (self-hosted VM + Caddy) — recommended for 24/7

The cheapest way to keep the bot running while your PC is off:
a ~$5/mo Linux VPS running `deploy/docker-compose.yml` (app +
Caddy auto-HTTPS), dashboard protected by `TRA_DASHBOARD_PASSWORD`.

**Full step-by-step guide: [deploy/CLOUD_DEPLOY.md](deploy/CLOUD_DEPLOY.md).**

```
# on the VM
git clone <repo> trading-bot && cd trading-bot/deploy
bash deploy.sh          # scaffolds .env on first run; edit it
bash deploy.sh          # builds + starts; https://$DOMAIN
```

## 4. Cloud (Fly.io)

```
fly auth login                            # one-time
fly apps create trading-bot               # one-time
fly secrets set ALPACA_KEY=... ALPACA_SECRET=... \
                ANTHROPIC_KEY=... FINNHUB_KEY=...
fly deploy --config infra/fly/fly.toml    # from repo root
```

Also set `TRA_DASHBOARD_PASSWORD` (`fly secrets set
TRA_DASHBOARD_PASSWORD=...`). Without a password the app only answers a
browser's state-changing request addressed to a loopback name or an IP
address: on a host name it treats the request as DNS rebinding and refuses
it (403), so KILL, Pause and every other button would fail. Behind the
HTTPS proxy the app sees plain http while the browser's origin is https;
the guard accepts that for the same host name at the default ports.

Cost target: **~$25/mo** on shared-cpu-1x with 1 GB RAM.

Notes:
- Top-level `Dockerfile` bundles the React frontend into the FastAPI
  image; the same `app.main:create_app` serves both at port 8000.
- `fly.toml` enables WS upgrade by default (Fly's proxy is WS-native).
- For Postgres swap (vs SQLite), `fly postgres create` then set
  `DATABASE_URL=postgres://...` in `fly secrets`. Run
  `python -m scripts.migrate_sqlite_to_postgres` once to copy.

## Observability

- `/api/metrics` exposes Prometheus text format.
- `infra/monitoring/prometheus.yml` scrapes locally.
- `infra/monitoring/grafana_dashboard.json` ships 14 panels covering
  P&L, tick latency, factor IC, write queue depth, memory, and
  optimizer rejection counter.
- `infra/monitoring/alert_rules.yml` + `alertmanager.yml` route
  breaker / kill / disconnect alerts to Slack (config the webhook in
  the SettingsDrawer or via env).

## Backup

- Hourly during RTH, daily otherwise: `backend/scripts/backup_to_s3.py`
- Configure `AWS_*` env vars + `S3_BACKUP_BUCKET` to enable.
- Local fallback: `backend/scripts/backup_db.py` writes to
  `<user_data_dir>/backups/`.
