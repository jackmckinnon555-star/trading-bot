# TRA Trading

Self-running algorithmic day-trading bot with a single-page operator dashboard. Auto-engages a DEMO mode within seconds of launch — no setup required to evaluate. Connect Alpaca paper credentials for paper trading; real-money live mode is gated behind a 7-check defense plus 30-day paper validation.

## What you get

- **Single dashboard route** with 11 live cards: status + control buttons, decision feed, equity curve, P&L by symbol, per-symbol charts with entry/exit markers, trade-detail modal, strategy summary (running / gated / recommended), ROI forecast, performance statistics (PSR · bootstrap CI · Wilcoxon · Ljung-Box · Jarque-Bera · Mann-Whitney by regime · CAPM α regression vs SPY), strategy-pair correlation matrix, open positions, today's trades.
- **~13 registered strategies** (13 in DEMO / 12 in PAPER-LIVE) behind a `PromotionGate` (30 days of paper history) plus a runtime `ConvictionGate`: every scored strategy starts UNLOCKED and places paper capital from boot; one whose realized record clears the gate's consistency bar is marked PROVEN (a consistency check, not an edge test), and a strategy that performs poorly is LOCKED to $0 until it re-earns conviction. LIVE stays behind the PromotionGate; the operator can override it with a confirm modal.
- **Three modes** — DEMO (real-time market data from a built-in paper data feed, virtual fills; the default no-creds boot), PAPER (Alpaca paper account), LIVE (gated). Header pill switches modes; backend soft-restarts the broker stack.
- **Hash-chained audit log** + **kill switch** + **DailyLossBreaker** (5-tier from -2% warn to -10% 7-day lockout) + **7-check live-trading lock** (env, verified LIVE key, daily arm flag, quiz, kill flag, engine kill state, account usable).
- **Statistical evaluation** done right — PSR / bootstrap-CI Sharpe / Wilcoxon / Ljung-Box / Jarque-Bera / Mann-Whitney / Newey-West HAC CAPM regression. NOT generic Pearson/OLS that doesn't apply to fat-tailed trade returns.
- **PyInstaller single-file Windows binary** (~120 MB) for friend-shareability — see `DEPLOY.md` and `SHARE.md`.

## Strategy lineup

| Strategy | Why |
|---|---|
| `MOMENTUM_DEMO`        | Demo heartbeat — keeps the dashboard alive. Never enabled in PAPER/LIVE. |
| `CALENDAR_SEASONALITY` | FOMC drift, month-end window-dressing, pre-Christmas drift, turn-of-month. Lowest crowding risk. |
| `EARNINGS_SHORT_VOL`   | Defined-risk credit spreads on earnings IV crush. Tail-month risk. |
| `LLM_EVENT`            | Claude reads SEC 8-K + news → typed thesis (HITL gated). Replication uncertain. |
| `MOMENTUM_V2`          | Top-50 S&P 500 by 5-day $-volume, regime + vol-target + ToD + spread-filtered. |
| `PAIRS_STAT_ARB`       | Russell 2000 cointegration with Kalman-filtered hedge ratio. |
| `MOMENTUM_BASELINE`    | Legacy hardcoded-AAPL strategy. Disabled by default; documented for transparency. |

**No expected-return or expected-Sharpe figure is published here.** The
per-strategy Sharpe ranges and the "$5–10k/yr" book target this section
used to carry were invented — written forward from a plan, never measured
— and were retired in P.98 along with `docs/strategies/expected_performance.md`.
The only performance sources are the **recorded verdicts** in
`docs/RESEARCH_LOG.md` (every pre-registered candidate R-001…R-006 has
come back `NO_EDGE`) and the **live conviction snapshot** on
`/api/strategies`.

Literature these strategies draw on: Lucca-Moench 2015 and Etula 2020 (`calendar_seasonality.py`), Gao-Xing-Zhang 2018 (`earnings_short_vol.py`), Krauss 2017 (`pairs_stat_arb.py`); `better_momentum.py` and `llm_event.py` name no paper inline. A citation motivates a rule — it is not evidence that the rule earns anything here, and no expected payoff is attached to any of them.

## Tech stack

- **Backend** — Python 3.12, FastAPI, asyncio, SQLAlchemy 2.0, aiosqlite (Postgres-ready), structlog, scipy, statsmodels
- **Trading / data** — alpaca-py v0.43.3, yfinance, Finnhub, Anthropic Haiku 4.5 (cached prompts), SEC EDGAR
- **Frontend** — React 18, Vite, TypeScript, Zustand, React Query, TanStack Table, Lightweight Charts, IBM Plex Mono
- **Infra** — PyInstaller (single-file desktop), Fly.io (1 GB VM, ~$25/mo), Prometheus + Grafana (14 panels), GitHub Actions release-build across Windows + macOS + Linux

## Quick start

```bash
# 1. Install (Python 3.12 + Node 20)
make install

# 2. Run dev (backend on :8000, frontend on :5173)
make dev
# → open http://localhost:5173
# → bot auto-engages DEMO within ~10s; first virtual trade ~30s
```

## Going from demo to paper

1. Open Settings (⚙ in header), paste Alpaca paper key + secret → Save & Connect.
2. Mode pill (top-left) → PAPER. Engine soft-restarts; same orchestrator now hits Alpaca paper.
3. Open Strategy Lab (🧪) → enable a cited strategy. Use the override-confirm modal to bypass the 30-day PromotionGate during evaluation.

## Going to LIVE

Seven gates, worked from **Settings → Go LIVE** (Ctrl-K → "Live readiness"):

1. LIVE trading enabled — the in-app typed-confirm toggle, or `LIVE_TRADING_ENABLED=1`
2. A LIVE Alpaca key in the **LIVE** credential slot, verified against the real-money host
3. Armed for today — set from the panel; expires at the next date
4. Live-trading quiz passed within 30 days
5. No active kill flag
6. The broker reports the live account usable (ACTIVE, not blocked, equity > 0)
7. The engine kill switch is not engaged (in-memory state, read live — a killed or flattened engine cannot place an order)

**Five of them (everything except "armed for today" and the engine kill switch) must pass to CONNECT; all seven are re-evaluated server-side on EVERY real-money order** (cached ≤ 30s, fail-closed on error).

Connecting is not trading. **Day one in LIVE every strategy is OFF** — you enable each one explicitly, and only if it clears a paper-consistency gate (30 days, 30 trades, realized Sharpe ≥ 0.5× its backtest, backtest ≥ 0.5). That gate is a CONSISTENCY check, not a claim of edge. LIVE is long-only, there is no options routing, per-trade risk starts at 0.25% of equity and widens to 0.50/0.75/1.00% over four weeks if no breaker fires, and on a sub-$25k margin account the PDT rule (3 day trades / 5 rolling business days) is counted and enforced.

## Statistical analysis

The `PERFORMANCE STATS · RESEARCH-BACKED` panel runs the right tests for trading-strategy evaluation:

| Test | Question it answers |
|---|---|
| **Probabilistic Sharpe Ratio** (Bailey-de-Prado 2014) | Is the headline Sharpe credible given fat tails? |
| **Bootstrap CI on Sharpe** (Politis-Romano 1994) | What's the non-parametric range? |
| **Wilcoxon signed-rank** | Is median trade P&L > 0? |
| **Ljung-Box** | Are wins/losses clustered (alpha or overfitting)? |
| **Jarque-Bera** | Are returns normal — or is the Sharpe lying? |
| **Mann-Whitney U** by regime | Does the strategy work in all regimes or only BULL? |
| **CAPM α regression** with Newey-West HAC | Is the edge just market beta? |
| **Pearson correlation matrix** with bootstrap CIs | Which strategies covary (drives diversification)? |

Tests deliberately excluded: naive Pearson on raw P&L (no benchmark), plain OLS (biased standard errors on serial / non-normal data), Granger causality (insufficient horizon), GARCH (overkill for retail).

## Deployment paths

1. **Local dev** — `make dev`. Default DEMO mode.
2. **Windows installer** — `make share` produces a single canonical
   `dist/TraTrading-Setup.exe` (~120 MB Inno-Setup wizard). The
   filename is stable across releases; version metadata lives inside
   the binary (right-click → Properties → Details → File version).
   `make clean-dist` enforces the convention so repeat builds never
   accumulate versioned duplicates.
3. **PyInstaller standalone** — `make build-installer` produces
   `backend/dist/TraTrading.exe` (~120 MB) for advanced operators
   who want the binary without the wizard.
4. **Cloud (Fly.io)** — top-level `Dockerfile` bundles frontend into
   the FastAPI image. `fly deploy --config infra/fly/fly.toml`.
   ~$25/mo, WS-native.

Full deployment instructions: `DEPLOY.md`.

## Project layout

```
backend/
  app/
    api/           — 22 routers (analytics_stats, audit, backtest, control,
                     earnings, events, health, live_lock, mode, strategies,
                     symbols, trades, training, ws, …)
    modules/
      analytics/   — performance-stats battery (PSR, bootstrap, Wilcoxon, …)
      audit/       — hash-chained JSONL writer + chain verification
      executor/    — paper / live executors, reconciler, kill switch
      market_data/ — Alpaca + yfinance + Finnhub + Anthropic + EDGAR
      risk/        — SmartSizer (vol-target + DD haircut + correlation kill),
                     CostModel, DailyLossBreaker, intraday-margin
      strategies/  — strategy suite (13 in DEMO / 12 in PAPER-LIVE) +
                     orchestrator + conviction gate + sleeve allocator +
                     promotion gate + edge-decay monitor
  scripts/         — backtest, hydrate_bars, monthly_report, stress_test
  tests/           — 548 unit + integration tests
  tra_trading.spec — PyInstaller spec
frontend/
  src/
    pages/         — Dashboard (single route)
    components/
      dashboard/   — StatusCard, DecisionFeed, EquityChart, PnlBySymbol,
                     SymbolChartGrid, OpenPositions, TodayTrades,
                     PerformanceStats, StrategyCorrelationMatrix,
                     ROIForecast, WelcomeCard, ModeSwitcher, …
      drawers/     — Settings, StrategyLab, Audit, LiveLockStatus,
                     RiskLimits
      charts/      — TradeChart (Lightweight Charts with markers),
                     EquityCurveLightweight, …
      primitives/  — StatBlock, Panel, Pill, DataGrid, Sparkline, …
infra/
  fly/             — Fly.io deploy config
  monitoring/      — Prometheus + Grafana (14-panel dashboard) + Alertmanager
.github/workflows/ — CI + release-build (PyInstaller across 3 OS)
docs/RESEARCH_LOG.md — pre-registered candidates + recorded verdicts
docs/strategies/   — expected_performance.md (RETIRED: its numbers were invented)
DEPLOY.md          — three deployment targets in detail
SHARE.md           — quick-start for a coworker receiving the binary
```

## Tests

- **548 backend** (unit + integration covering safety harness, executors,
  strategies, optimizer, statistics, all P.21/P.22 endpoints)
- **59 frontend** (component smoke + AppFrame + Dashboard)
- TypeScript clean (`pnpm tsc --noEmit`)
- Run all: `make test`

## Honest disclaimers

- **Past performance is not indicative of future results.** Cited Sharpe ranges are research averages.
- **The DEMO strategy isn't profitable** — it's a synthetic-feed visualization to keep the dashboard alive.
- **Mega-cap pure momentum has near-zero net Sharpe after costs.** Real edge comes from the diversified 4-strategy book + cited research, not from "buy AAPL because RSI < 30."
- **Don't put rent money in this.** Even the Sharpe-1.0 strategies have months that lose 4-8x what they normally gain. Position sizing and tail discipline matter more than picks.

## Honest pivot history

The repo's `~/.claude/plans/look-at-this-linkedin-groovy-key.md` is the
honest decision log. Notable pivots:

- **P.18 → P.19 reset** — abandoned the multi-page Bloomberg-screenshot UI; rebuilt as a single self-running operator screen.
- **P.19 → P.20** — added per-symbol price charts with trade markers + plain-English decision feed + ROI forecast.
- **P.20 → P.21** — disabled the legacy zero-edge baseline strategy; added PromotionGate override + backtest visualizer + alert config + first-run welcome card + WS-driven invalidation + risk-limits panel.
- **P.21 → P.22** — research-backed statistical analysis (PSR, bootstrap, Wilcoxon, Ljung-Box, Jarque-Bera, Mann-Whitney, CAPM); deliberately rejected the naive Pearson + OLS template.
- **P.22 → P.23** — strategy-correlation heatmap, full backend test coverage of P.21/P.22 endpoints, real SPY benchmark wiring for CAPM regression.

## License

MIT. See `LICENSE`.
