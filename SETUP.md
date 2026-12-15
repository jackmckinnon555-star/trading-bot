# Setup Prerequisites

Before running `make install` or `make seed`, you need:

## Required tools

1. **Python 3.12** (or newer 3.x)
   - Windows: download from https://www.python.org/downloads/ — check "Add Python to PATH" during install
   - macOS: `brew install python@3.12`
   - Linux: `apt install python3.12` or distro equivalent

2. **uv** (Python package manager — much faster than pip)
   - Windows: `powershell -c "irm https://astral.sh/uv/install.ps1 | iex"`
   - macOS/Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`
   - Verify: `uv --version`

3. **Node.js 20+**
   - Download from https://nodejs.org/ — choose 20 LTS
   - Verify: `node --version`

4. **pnpm** (faster Node package manager)
   - `npm install -g pnpm@9`
   - Verify: `pnpm --version`

5. **Git** (for version control)
   - Download from https://git-scm.com/

6. **SQLite CLI** (optional but useful)
   - Bundled with Python; `sqlite3` command on macOS/Linux
   - Windows: download from https://www.sqlite.org/download.html

## After installing prerequisites

```bash
# 1. Configure
cp .env.example .env
# Edit .env with your Alpaca paper API keys

# 2. Install all dependencies
make install

# 3. Initialize database + load S&P 500 + seed synthetic trades
make seed

# 4. Run dev servers
make dev
```

## Verifying setup

After `make seed` completes, you should see:

- `data/trading.db` exists with all 16 tables
- `data/universe/sp500.json` exists with ~500 entries

Then `make dev` should boot:
- Backend at `http://localhost:8000`
- Frontend at `http://localhost:5173`

Open `http://localhost:8000/api/health` — should return `{"status":"OK"}`.

## Troubleshooting

If `make install` fails on Python deps, try:
```bash
cd backend
uv sync --all-extras
```

If `make seed` fails on Alembic:
```bash
cd backend
uv run alembic upgrade head
```

## Alpaca paper account

You need an Alpaca paper trading account (free):
1. Sign up at https://app.alpaca.markets/signup
2. Generate API keys at https://app.alpaca.markets/paper/dashboard/overview
3. Add to `.env` as `ALPACA_KEY` and `ALPACA_SECRET`

Free tier (Basic data plan): IEX feed only, 30-symbol cap. Sufficient for M0-M5 development.

For M6+ live trading or 50-symbol universe, upgrade to Algo Trader Plus ($99/month).
