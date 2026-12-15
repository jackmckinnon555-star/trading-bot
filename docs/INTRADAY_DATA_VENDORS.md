# Intraday data vendors — honest comparison (P.70.D)

> **Status: scaffold + recommendation only. Nothing here is purchased, and no
> key is bundled.** Choosing and funding a vendor is the operator's decision.
> This document exists so that decision is informed; the code in
> `backend/app/modules/market_data/intraday_source.py` is the inert plug-in
> point that lets a funded vendor slot in without a rewrite.

## Why this is needed

The keyless data stack (Alpaca IEX + yfinance) gives at most **~9 trading days
of 5-minute bars** through the live ring, and yfinance intraday history is
~7–30 days. That is far too thin to honestly validate the **intraday**
strategies — `ORB_BREAKOUT` and `SMALL_CAP_RUNNER` — on the bar-replay harness:
the daily `BarReplayBacktest` returns `INSUFFICIENT_HISTORY` for them, and the
new intraday harness (`intraday_bar_replay.py`) returns `INSUFFICIENT_SAMPLE`
on the few days of data that exist.

Deep intraday history (months–years of 1- or 5-minute bars) would let
`IntradayBarReplayBacktest` run those strategies through the **same honesty
gates** as the daily harness — real bars, ≥ N trades, Sharpe ≥ 0.5, DSR ≥ 0.95,
time-of-day-bias < 0.30, regime-variance < 0.50, and costs may not exceed
**200% of gross** — stored as a percentage, passed as a ratio at
`scripts/backtest.py:1994` — so they can be iterated on evidence instead of
narrative.

**This adds no edge today.** It is the *enabler* for future honest iteration.

## The candidates

| Vendor | Intraday history depth | Coverage | Cost (indicative) | Integration effort |
|---|---|---|---|---|
| **Polygon.io** | 1-min/5-min back to ~2003 on the Stocks Starter+ tiers | All US equities + (higher tiers) options | ~$29–$199/mo by tier | **Low** — simple REST aggregates (`/v2/aggs/...`); maps cleanly onto our `Bar` shape |
| **Databento** | 1-min/tick, very deep; full depth-of-book if wanted | All US equities + futures + options | Usage-based; a backfill is a one-off $ charge, not a subscription | **Medium** — richer API + schemas; more to map, but no monthly lock-in |
| **Alpaca (Unlimited / Algo Trader Plus)** | Full SIP intraday history | US equities + options | ~$99/mo | **Lowest** — we already speak Alpaca; same client, just the paid market-data entitlement (removes the IEX-only / short-history limits) |

## Recommendation

- **Cheapest path to "validate ORB/SMALL_CAP honestly":** **Alpaca Algo Trader
  Plus (~$99/mo).** We already have the Alpaca client and a paper key; the paid
  market-data entitlement lifts the IEX-only + short-history limits with the
  *least* new code — likely just deepening the existing `intraday_bars` fetch
  window. Best effort-to-value ratio for this codebase.
- **Best raw history depth for backtesting:** **Polygon.io.** Years of minute
  bars at a modest monthly cost, with a trivially-mappable REST API. Pick this
  if the goal is a large historical backtest rather than live data.
- **Most flexible / no monthly lock-in:** **Databento.** Pay once for a deep
  historical backfill; ideal if you want a one-time research dataset and don't
  need an ongoing live feed.

For *this* project's near-term need (validate two intraday strategies on the
replay harness, no live-feed change yet), **Polygon.io** is the cleanest fit:
deep history, low cost, trivial integration. Alpaca is the better choice if the
intent is to *also* improve the live intraday feed.

## How to plug one in (once funded)

1. Set the vendor + key in the environment (no key is ever committed):
   - `TRA_INTRADAY_VENDOR=polygon` (or `databento`)
   - `TRA_POLYGON_API_KEY=…` (or `TRA_DATABENTO_API_KEY=…`)
2. Implement the real HTTP fetch in the matching client in
   `intraday_source.py` (the `intraday_bars` method currently raises
   `NotImplementedError` — that is the one spot to fill in).
3. Feed the fetched `Bar` lists into `IntradayBarReplayBacktest(bars=…)` and
   read the verdict from `evaluate_intraday(trades)`.

Until a key is set, `build_intraday_source(...)` returns an **inert** client
(`enabled == False`) that raises `IntradaySourceNotConfigured` rather than
contacting any vendor. **The bot never buys data on its own.**
