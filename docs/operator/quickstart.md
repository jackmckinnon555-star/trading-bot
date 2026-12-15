# TRA Trading — Operator Quickstart

5 steps from "received a download link" to "trading paper money."

---

## 1. Download

Your contact sent you **`TraTrading-Setup.exe`** (~120 MB). One file.
That's it. The filename never changes across releases — version
information is inside the binary (right-click → Properties → Details →
File version).

## 2. Install

Double-click `TraTrading-Setup.exe`.

- **First-time SmartScreen warning** (only happens once per binary):
  *"Windows protected your PC."* Click **More info → Run anyway**.
  This is expected for unsigned binaries; future runs skip the prompt.
- **Wizard appears** → **Next → Install**. The installer is per-user;
  no admin password / UAC prompt.
- On **Finish**, the **"Launch TRA Trading"** checkbox is pre-checked.
  Leave it; click **Finish**.

The app installs to `%LOCALAPPDATA%\Programs\TraTrading\` and adds a
Start-menu entry + optional Desktop shortcut.

## 3. First launch

- No console window appears — the app runs quietly with a **system-tray
  icon** (logs live at `%LOCALAPPDATA%\TRA\TRA Trading\Logs\`).
- Within ~12 seconds, TRA Trading opens the dashboard as a **standalone
  app window** (Edge/Chrome app mode) at `http://127.0.0.1:8765`; it
  falls back to a plain browser tab when no Chromium browser is
  installed. If TRA Trading is already running, launching again just
  opens a window to the running instance rather than starting a second
  copy.
- **Closing the window does NOT stop the bot** — the engine keeps
  running in the tray. Quit via the tray icon or **Settings → Quit
  TRA Trading**.
- The dashboard renders with **DEMO** mode active — virtual capital,
  real-time market data (built-in Alpaca feed). No API keys required.
- A **first-run tour** highlights the most-important surfaces. Click
  **Next** through the 9 steps, or **Skip** at any time to dismiss.

## 4. Watch DEMO trade

- The strategies evaluate **real-time market data** with virtual fills;
  during market hours the validation book starts placing trades within
  the first minutes (the **BASELINE**-pilled rows in the trade log).
- The **Quick Rundown** panel at the top of the dashboard shows live
  P&L + candlestick charts of whatever the bot is trading. Click any
  candle tile to drill into the most recent trade for that symbol.
- The **Live Decisions** feed (left of the dashboard) scrolls every
  decision the bot makes — entries, skips, stop hits.
- The app-window **title bar** updates with live P&L (e.g. `+$23.40 ·
  TRA Trading · DEMO`) on every page, so you can glance at the taskbar.

## 5. (Optional) Connect Alpaca paper for real-data trading

DEMO is fully functional without keys. To trade against a real Alpaca
paper account:

1. Click the **⚙ Settings** icon in the header (or press `Ctrl+Shift+S`).
2. Paste your **Alpaca paper key + secret** in the Broker section.
   Free to get at `alpaca.markets` (paper accounts are free).
3. Click **Test connection** — should show
   `✓ OK — Account: PA12345… (847ms)`.
4. Click the **mode pill** (top-left, currently amber "DEMO") → switch
   to **PAPER**. The bot keeps running through the swap.
5. Now you're trading the real Alpaca paper account. Watch the
   strategies fire against real-feed bars.

## Critical actions

- **🛑 KILL** (`Ctrl+Shift+K`) — cancels the open orders this app placed
  and closes the positions this app holds in the current mode (each close
  is sized to this app's own shares), and halts new trading until you
  press Start. If a close is refused, or one of this app's stop or target
  orders can't be cancelled, it also cancels every other open order on
  that symbol, a manual one included, so the position can close. Used as
  the nuclear option; partial fills can't be undone.
- **⏸ PAUSE** (`Ctrl+Shift+P`) — stops new entries; existing exits still run.
- **▶ RESUME** (`Ctrl+Shift+R`) — resumes after pause.
- **Ctrl+K** — command palette (every action in the app).
- **`Shift+?`** — full hotkey reference.

## What surfaces as toasts

Bottom-right of the screen, you'll see a toast notification when:

- 🛑 **An automatic kill engages** (the daily-loss breaker's flatten tiers,
  for example) — a red toast the moment it engages, replaced by the
  outcome when the flatten finishes: "NOT confirmed" with how many
  positions were not confirmed closed (stays until dismissed), or
  "finished" when every position is confirmed closed. A KILL you press
  yourself reports its result where you pressed it instead.
- 🛑 **The daily-loss breaker escalates** — WARN (-2%) is an amber toast that
  clears; PAUSE (-3%) and the kill tiers (-5% / -7% / -10%) share one red
  toast that stays until dismissed.

Mode switches show their own result where you made them, and a strategy
that stands itself down (lifecycle decay, for example) appears in LIVE
DECISIONS, not as a toast.

## Where to learn more

- Press **`Ctrl+Shift+E`** (or click 🎓) to open the **Learn drawer** — a 30-min
  curriculum covering day-trading basics, the four-tier learning
  architecture, statistical tests in plain English, compliance, an
  A-Z glossary, and a curated reading list of public research.
- Press **`Ctrl+Shift+H`** (or click ℹ️) for the **Help drawer** — sections for
  what-is-this / modes / strategies / statistical tests / keyboard
  shortcuts / safety controls.

## Going LIVE (real money)

Your LIVE keys go in their own **LIVE account** credential slot,
separate from the paper slot — the venue the bot trades is derived
from the MODE plus which slot holds a key, so a paper key can never
send a real-money order (and the built-in shared key is paper-only).

Seven checks guard LIVE:
1. **LIVE trading enabled** — the in-app typed-confirm toggle. It is
   stored for your Windows user, outside the install directory, so you
   enable it once: it survives restarts, DEMO/PAPER/LIVE switches and
   installer upgrades. (A headless/server deployment can instead set
   `LIVE_TRADING_ENABLED=1` in its environment.)
2. **LIVE key saved + verified** — saved in the LIVE slot and proven
   against the real-money host by "Test connection"
3. **Armed for today** — set from the Go LIVE panel; expires at the
   next date, so you re-arm every trading day
4. **Quiz passed** within the last 30 days
5. **No active kill flag**
6. **Account usable** — the broker reports it ACTIVE, not blocked,
   equity > 0
7. **Engine kill switch not engaged** — the in-memory kill state, read
   live, so a killed or flattened engine cannot place an order

**Five of them (everything except "armed for today" and "engine kill
switch not engaged") must pass to CONNECT; all seven are re-checked
server-side on EVERY real-money order.** Any evaluation error fails
CLOSED — no order.

Work through them in **Settings → Go LIVE** (or Ctrl-K → "Live
readiness"), which shows each gate, why it is failing, and the one
action that satisfies it.

Connecting is not trading. **Day one in LIVE, every strategy is OFF.**
You arm them one at a time in **Strategy Lab**, each behind a
paper-consistency gate (30 days, 30 trades, realized Sharpe ≥ 0.5× its
backtest). A typed override of that gate exists; it is recorded as a
critical event and expires after 7 days. Arming a strategy also needs an
alert channel (ntfy push, Slack or e-mail) proven with its Test button in
the last 7 days, and every real-money order needs **Arm for today** in
the Go LIVE panel. LIVE is
long-only, options routing does not exist, and per-trade risk starts
at 0.25% of equity in week 1.

If the account is a margin account under $25k, the PDT rule applies:
3 day trades per 5 rolling business days. The bot counts them and
refuses an intraday entry once the headroom is gone.

**Past performance is not indicative of future results.** Connect
real money only after extensive paper validation.
