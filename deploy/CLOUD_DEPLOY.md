# Running TRA Trading 24/7 in the cloud

The desktop app stops when your PC turns off. To keep the bot
trading around the clock, run it on a small always-on Linux server
("VPS") and open the same dashboard from any browser. This guide
takes you from nothing to a password-protected HTTPS dashboard in
roughly 30 minutes.

**What it costs:** the VM is the only required expense — about
**$5–7/month** (Hetzner CX22 ≈ €4.5/mo, DigitalOcean Basic $6/mo,
or any equivalent 2 GB-RAM Ubuntu box). Alpaca paper trading is
free. An Anthropic key is optional and metered (the app caps spend,
default $250 / 30 days).

**What you get:** the exact same app — same dashboard, same
strategies, same reports — running headless in Docker, protected by
your password over HTTPS.

---

## Before you start

1. **A VPS** — create one at [Hetzner](https://www.hetzner.com/cloud)
   (CX22) or [DigitalOcean](https://www.digitalocean.com) (Basic
   Droplet). Choose **Ubuntu 24.04**. Allow inbound ports **22, 80,
   443** in the provider firewall.
2. **A domain or subdomain** you control (e.g. `bot.example.com`).
   Create a **DNS A record** pointing it at the VM's public IP.
   (Caddy uses this to issue a free HTTPS certificate automatically.)
3. **SSH access** to the VM (the provider shows you how).

## Step 1 — get the code onto the VM

```bash
ssh root@YOUR_VM_IP
git clone <your-repo-url> trading-bot   # or: scp -r the folder up
cd trading-bot/deploy
```

No git remote? From your PC:
`scp -r D:\Claude\trading-bot root@YOUR_VM_IP:~/trading-bot`
(excluding `backend/.venv`, `frontend/node_modules`, `dist/` saves a
lot of upload time — they are rebuilt inside Docker anyway).

## Step 2 — configure

```bash
bash deploy.sh        # first run creates deploy/.env and stops
nano .env             # fill it in
```

At minimum set:

| Variable | What |
|---|---|
| `DOMAIN` | Your DNS name (must already resolve to the VM IP) |
| `TRA_DASHBOARD_PASSWORD` | Long random passphrase — this is the dashboard login |
| `MODE` | `PAPER` (recommended) or `DEMO` |
| `ALPACA_KEY` / `ALPACA_SECRET` | Optional in PAPER (built-in shared paper key is the fallback); required for your own account |
| `EDGAR_USER_AGENT` | Set a real contact email (SEC requirement) |

Optional: `ANTHROPIC_KEY` (LLM strategy + narratives),
`FINNHUB_KEY` (earnings/news), `SLACK_ALERTS_WEBHOOK` (alerts).

## Step 3 — launch

```bash
bash deploy.sh
```

This builds the image (first build ~5–10 min) and starts two
containers: the app and a Caddy proxy that obtains the HTTPS
certificate. Then open **`https://bot.example.com`** — you'll see
the password screen; log in with `TRA_DASHBOARD_PASSWORD`.

Verify it's healthy:

```bash
docker compose ps                 # both services "running (healthy)"
docker compose logs -f app        # watch the engine boot
```

---

## Day-2 operations

### Updating to a new version

```bash
cd ~/trading-bot && git pull      # or scp the new code up
cd deploy && bash deploy.sh       # rebuilds + restarts in place
```

### Backing up (SQLite DB + reports live on the `tra_data` volume)

```bash
cd ~/trading-bot/deploy
docker compose stop app
docker run --rm -v deploy_tra_data:/data -w / alpine \
    tar czf - data > ~/tra-backup-$(date +%F).tgz
docker compose start app
```

Restore (onto a fresh VM after `docker compose up -d` once):

```bash
docker compose stop app
docker run --rm -i -v deploy_tra_data:/data -w / alpine \
    tar xzf - < ~/tra-backup-YYYY-MM-DD.tgz
docker compose start app
```

(Volume name is `<project>_tra_data`; `docker volume ls` shows the
exact name if your directory isn't `deploy`.)

The app also writes its own daily DB backups (14-day retention) to
the volume under `/data/.local/share/`.

The audit log and kill flags share that per-user folder.
`docker-compose.yml` sets `TRA_ALLOW_DEFAULT_DATA_DIR=1` because the app
refuses to start when `DATABASE_URL` names a separate database while
`TRA_DATA_DIR` is unset (a guard that stops a scratch copy from writing
into a real audit log). Leave it set: without it the container stops at
boot with `DataDirIsolationError`.

### Logs

```bash
docker compose logs -f app       # engine + API
docker compose logs -f caddy     # TLS + access
```

### Reports

The daily/weekly/monthly/quarterly/seasonal/annual HTML reports are
written to `/data/reports` on the volume. Easiest viewing: download
via `scp`, or `docker compose cp app:/data/reports ./reports`.

---

## What happens when things restart?

- **PAPER mode is resilient by design.** Every entry is a bracket
  order — the stop-loss and take-profit legs live **on Alpaca's
  servers**, so open positions stay protected even if the app or the
  whole VM is down. On boot, the Reconciler (every 30 s) resyncs the
  database against Alpaca's actual orders and positions.
- **DEMO mode** keeps its virtual book in-process; a restart resets
  open virtual positions (closed-trade history persists in the DB).
  In the cloud DEMO simply runs continuously, so this rarely matters.
- The compose file uses `restart: unless-stopped`, so containers
  come back automatically after a VM reboot or crash.

## Security notes

- The app container is **never exposed directly** — only Caddy
  (80/443) is public, and every `/api` + websocket request requires
  the dashboard password (rate-limited, constant-time compared,
  HttpOnly session cookie).
- Keep `deploy/.env` private (`chmod 600 .env`; never commit it).
- The dashboard password is the only login — make it long. Rotate it
  by editing `.env` and `docker compose up -d` (existing sessions
  expire within 7 days, or immediately on password change).
- Optional hardening: restrict port 22 to your IP in the provider
  firewall, and enable unattended security updates on Ubuntu.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `https://…` shows a Caddy error / no cert | DNS A record not propagated yet, or ports 80/443 blocked by the provider firewall. `docker compose logs caddy`. |
| Password screen loops | Cookie blocked? Use the domain (not the bare IP) — the session cookie is same-origin. |
| App container restarting | `docker compose logs app` — most common is a malformed `.env` value. |
| "image build is broken" | The first `docker compose up --build` on the VM **is** the build verification — the image is not pre-built on the desktop machine. Report build errors with the log tail. |
