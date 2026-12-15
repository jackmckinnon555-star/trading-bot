# TRA Trading — desktop app

A standalone, capital-agnostic, multi-strategy retail trading platform.
This package contains a single executable that runs the entire stack
(backend + dashboard) on your machine.

## Quick start

1. **Unzip** this archive somewhere convenient (Desktop, Documents…).
2. **Double-click** `TraTrading.exe` (Windows) or `TraTrading` (macOS / Linux).
3. The dashboard opens as a **standalone app window** (Edge/Chrome app
   mode) at `http://127.0.0.1:8765`; it falls back to a plain browser
   tab when no Chromium browser is found. If TRA Trading is already
   running, launching again just opens a window to the running instance
   rather than starting a second copy. DEMO and PAPER work out of the
   box (a shared Alpaca paper key is built in); optionally:
   - Paste your own Alpaca API key + secret (free at
     https://alpaca.markets) to trade your own paper account
   - Paste an Anthropic key for the LLM event strategy
4. Done. Trading begins on the next regular-trading-hours tick.

> **Closing the window does NOT stop the bot** — the engine keeps
> running in the system tray. Quit via the tray icon's **Quit** or
> **Settings → Quit TRA Trading** in the dashboard.

## Where your data lives

All persistent state is stored under your OS's per-user data directory:

| OS | Path |
|---|---|
| Windows | `%LOCALAPPDATA%\TRA\TRA Trading\` |
| macOS | `~/Library/Application Support/TRA Trading/` |
| Linux | `~/.local/share/TRA Trading/` |

Inside that directory:
```
data/trading.db       # SQLite — your trades, signals, audit, positions
audit/YYYY-MM.jsonl   # hash-chained audit log for live-trading compliance
backtest/bars/        # parquet cache of historical bars (per symbol)
universe/             # universe snapshots
```

## Where your secrets live

API keys are stored in the **OS-native keychain**, not on disk:

| OS | Keystore |
|---|---|
| Windows | Credential Manager (DPAPI-encrypted, per-Windows-user) |
| macOS | Keychain (AES-256, prompts for unlock) |
| Linux | Secret Service (gnome-keyring / KWallet) |

Plaintext credentials never leave your browser → backend, and the backend
never echoes them back. Only the last 4 characters appear as a preview
in the Settings page.

To inspect or remove credentials manually:
- **Windows**: `rundll32.exe keymgr.dll, KRShowKeyMgr` → "TRA Trading" entries
- **macOS**: Keychain Access → search for "TRA Trading"
- **Linux**: `seahorse` → "Login" keyring → "TRA Trading"

## What's built in

- **8-factor momentum baseline strategy** on Alpaca paper (long-only AAPL by default)
- **Hash-chained audit log** of every trade decision (5-year retention friendly)
- **5-tier daily-loss breaker** that auto-flattens at -5% of equity
- **Per-strategy P&L attribution** + Sharpe-proportional sleeve allocator
- **56-combo ATR optimizer** with Deflated Sharpe acceptance gate
- **Capital-agnostic sizing** — every cap in % of equity, tested at $5k and $5M
- **Real-bar backtest simulator** with Monte Carlo bootstrap

## Live trading is disabled by default

Going live requires:

1. A 5-question quiz that must be passed every 30 days
2. The operator checklist in `OPERATIONS.md`
3. A 4-week ramp from 0.25% per-trade risk to 1.0%
4. No active kill flag
5. LIVE trading enabled (in-app typed confirm, or `LIVE_TRADING_ENABLED=1`)
   AND your own LIVE Alpaca key saved in the LIVE credential slot and
   verified against the real-money host
6. Arming for today — re-done every trading day

All of it is worked from **Settings → Go LIVE** in the app. Day one in
LIVE, every strategy is OFF until you enable it individually.

Past performance is not indicative of future results. Trading involves
substantial risk of loss; only deploy capital you can afford to lose.

## Updating

Each release ships as a single zip with a date-stamped folder name. To
update: download the new zip, unzip, and replace your existing
`TraTrading.exe`. Your data and credentials are preserved (they live
outside the binary).

## Troubleshooting

**"Windows protected your PC" / SmartScreen warning**: this binary is
not yet code-signed. Click "More info" → "Run anyway". Code-signing
arrives in the next release tier.

**"App is damaged" on macOS**: Apple notarization not yet enabled. Run
`xattr -cr ~/Downloads/TraTrading.app` to clear the quarantine flag.

**Can't save credentials on Linux**: the OS keychain backend isn't
running. Install `gnome-keyring` (GNOME) or `kwalletd` (KDE), then start
it before launching the app.

**Port already in use**: pass `--port 9123` (or any free port) on the
command line.

**Logs**: `<user_data_dir>/../logs/tra-trading.log` (location varies
slightly by OS — check `paths.user_log_dir()` output in the app log).

## Support

- Repo: https://github.com/yourname/tra-trading (replace before publishing)
- Issues: https://github.com/yourname/tra-trading/issues
- Operator runbook: `OPERATIONS.md`
- Security disclosures: `SECURITY.md` (TODO)
