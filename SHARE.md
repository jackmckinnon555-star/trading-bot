# TRA Trading — quick start (for coworker)

You've been sent **one Windows installer** that bundles a complete
algorithmic day-trading bot. No Python, no Node, no setup.

## What's inside

```
TraTrading-Setup.exe   ← run this. One file. The version is stamped
                          inside (right-click → Properties → Details →
                          File version) — the filename never changes
                          across releases.
```

## How to run

1. Double-click `TraTrading-Setup.exe`. Windows may show a SmartScreen
   warning the first time (unsigned binary) — click **More info →
   Run anyway**. (One-time per binary; later runs skip this step.)
2. Wizard appears → **Next → Install** (per-user install, no admin
   prompt) → **"Launch TRA Trading"** is pre-checked → **Finish**.
3. TRA Trading opens the dashboard as a **standalone app window**
   (Edge/Chrome app mode) at `http://127.0.0.1:8765`, usually within
   ~12s. If TRA Trading is already running (it lives in the system
   tray), launching it again just opens a window to the running
   instance — it never starts a second copy. **Closing the window
   does NOT stop the bot** — the engine keeps running in the system
   tray. Quit via the tray icon or **Settings → Quit TRA Trading**.
4. **First-run tour** walks through the dashboard's key surfaces; press
   **Next** through it or **Skip** to dismiss.
5. Within 30 seconds you'll see the dashboard with **DEMO MODE**
   running — virtual capital, **real-time market data** (built-in
   Alpaca IEX feed), real strategy code. No keys required.
6. **First-run tip:** press `Ctrl+Shift+E` (or click the 🎓 icon in the
   header) to open the **Learn drawer** — a 30-minute curriculum covering
   day-trading basics, the bot's four-tier learning architecture,
   statistical tests in plain English, compliance, and a glossary.
   Recommended before deploying any real capital.
7. Want a Bloomberg-style snapshot? The **Quick Rundown** at the top
   of the dashboard shows live P&L + candlestick charts of whatever
   the bot is currently trading.

## Hotkeys + command palette

- `Ctrl+K` — command palette (every action in the app)
- `Shift+?` — hotkey reference
- `Ctrl+Shift+` then `S` Settings · `L` Strategy Lab · `A` Audit ·
  `H` Help · `E` Learn · `T` Time Machine
- `Ctrl+Shift+K` KILL · `Ctrl+Shift+P` Pause · `Ctrl+Shift+R` Resume

## Critical events surface as toasts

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

## What's running by default

- **~13 strategies register in DEMO** (12 in PAPER/LIVE) and trade
  real-time market data with virtual fills. Some hold paper capital and
  some sit at $0 depending on their realized record — the **conviction
  gate** decides, and it governs DEMO/PAPER only. Note what that gate
  is and is not: it is a *consistency* check on a strategy's own
  realized record, **not an edge test**, so "holds capital" never means
  "has been shown to make money". **MOMENTUM_DEMO** is a visual-only
  heartbeat (no orders); **HELLO_WORLD** is a smoke test.
- See the full roster + each strategy's live thinking in **Strategy
  Lab** (🧪 top-right) and the **BOT THINKING** strip at the top of the
  dashboard.
- **Audit log + kill switch + the live-trading lock** all live and
  visible in Settings (⚙). The lock has five checks to connect a live
  account and two more — "armed for today" (re-armed daily) and "engine
  kill switch not engaged" — for every real-money order.

## Strategy lineup — and what the evidence actually says

Read this section before you consider connecting real money.

**No strategy has demonstrated an edge.** Every one of these has been run
through the project's own daily-replay harness on real bars, and **every
verdict on record is NO_EDGE or INSUFFICIENT_SAMPLE**. Not one has ever
produced an `EDGE_DETECTED` verdict on real bars. Two `EDGE_DETECTED`
results exist on disk and both are invalid: one ran on a curated
16-trade synthetic fixture that bypassed the harness's own honesty gates,
the other on synthetic fallback bars.

| Strategy | What it does | Real-bar verdict |
|---|---|---|
| Calendar Seasonality | FOMC drift + month-end + Santa rally | un-backtestable (event-driven; synthetic verdict discarded) |
| LLM Event Trader | Claude reads 8-K + news → typed thesis (HITL gated) | needs an Anthropic key; no real-bar verdict |
| Better Momentum | Top-50 S&P, regime-gated, vol-targeted | NO_EDGE (intraday; not honestly backtestable keyless) |
| Pairs Stat-Arb | Russell 2000 cointegration with Kalman β | no real-bar verdict (fixture result is pipeline evidence only) |
| RSI2 / IBS / 52-week-high / Turn-of-month / Cross-asset / Donchian / Low-vol | daily anomaly strategies | **NO_EDGE** on real daily bars |
| Earnings Short Vol | credit spreads on earnings IV crush | **NOT TRADEABLE** — requires options routing, which exists in no mode |

**There is no return projection here, and there should not be.** The
honest record from ~10 weeks of paper trading is in the app itself
(Reports → any cadence). At the time of writing it is 30 closed trades
for a net loss, on an account that is down double digits from its
starting point, with a daily-loss breaker and a kill switch having fired.

The app's own readiness surface says the same thing, verbatim:

> The per-strategy verdict is a PAPER-CONSISTENCY gate (30 days, 30
> trades, realized Sharpe >= 0.5x backtest, backtest >= 0.5) - it is NOT
> a claim that a strategy has an edge. Nothing here has cleared the DSR
> >= 0.95 bar. Every Sharpe is shown with its n.

## Going from demo → real money (if you want to)

**The software being safe is not the same as the strategies being
profitable.** Everything below is about the former. On the latter, see
the section above.

1. **Get an Alpaca paper account** — free at alpaca.markets.
2. **Settings (⚙) → Paper account** → paste API key + secret → Save &
   Connect.
3. Mode pill (top-left) → **PAPER**. The bot keeps running through the
   swap, now trading the real Alpaca paper account.
4. Run it. PromotionGate watches the realized record.
5. Real money needs a **separate LIVE key** in **Settings → LIVE account
   · REAL MONEY** — the paper slot and the built-in key are paper-only
   and can never trade live.
6. **Five lock checks** must pass to connect to a live account; two
   more — "armed for today" (re-armed each day) and "engine kill switch
   not engaged" — are required for every real-money order. All seven are
   visible in Settings → Go LIVE. Don't skip them.
7. A **verified alert channel is required** before any strategy can be
   armed in LIVE — an ntfy phone push (free, no account), a Slack webhook
   or a Gmail App Password, set up in Settings and proven with the Test
   button. It expires after 7 days. Strategies are armed one at a time in
   **Strategy Lab**.

## What's the demo trading?

DEMO trades **real-time market data** (built-in Alpaca IEX feed; falls
back to yfinance if unreachable) with **virtual fills** — real strategy
decisions, honest P&L, zero real money. The core universe:

```
AAPL, MSFT, NVDA, GOOGL, AMZN, META, TSLA, AMD, AVGO, COIN, PLTR,
SOFI, RIVN, AFRM, SHOP, NET, INTC, CRM
```

The **Demo Heartbeat** strategy you'll see in the roster is visual-only
(it places no orders — it exists to make the dashboard feel alive). The
cited strategies above are where real edge lives.

## Statistical analysis

The dashboard's `PERFORMANCE STATS · RESEARCH-BACKED` panel runs the
right tests for trading-strategy evaluation (NOT generic regression):

- **PSR** (Bailey-de-Prado) — adjusts Sharpe for fat tails
- **Bootstrap CI on Sharpe** (Politis-Romano stationary bootstrap)
- **Wilcoxon signed-rank** — non-parametric "is median P&L > 0?"
- **Ljung-Box** — autocorrelation diagnostic
- **Jarque-Bera** — fat-tail / skew test
- **Mann-Whitney U** by regime — works in BULL but not CHOPPY?
- **CAPM α regression** (Newey-West HAC) — is the edge just market β?

## Safety controls

- Big red **KILL** button — cancels the open orders this app placed,
  closes the positions this app holds in the current mode and halts new
  trading until you press Start. If a close is refused, or one of this
  app's stop or target orders can't be cancelled, it also cancels every
  other open order on that symbol, a manual one included, so the position
  can close
- Yellow **PAUSE** — stops new entries; existing exits keep firing
- **DailyLossBreaker** — automatically halts at -2% / -3% / -5% / -7%
  / -10% drawdown tiers
- **Live-trading lock — seven gates** — every gate, why it is failing,
  and the action that fixes it live in Settings → **Go LIVE**. Five must
  pass to connect a real account; all seven are re-checked on every
  real-money order (so you re-arm each trading day, and a killed engine
  cannot place one), and LIVE starts with every strategy OFF.

## Bug reports / questions

The bot is single-binary; data lives in
`%LOCALAPPDATA%\TRA\TRA Trading\data\trading.db` (SQLite).
Audit log is hash-chained at `…\audit\YYYY-MM.jsonl` for chain-of-custody.

Past performance is not indicative of future results. This is a
research/training tool — don't put rent money in it.
