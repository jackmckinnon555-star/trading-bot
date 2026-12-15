"""scripts/backtest.py — strategy backtest CLI.

Per pivot plan §P.11.6 / §P.11.41 step 10 + §P.12.1 T1.B. Runs a
strategy across a historical date range and produces an honest,
cost-net Sharpe verdict.

Usage:
    # Default: real Alpaca bars from parquet cache (priming via
    # `python -m scripts.hydrate_bars`).
    python -m scripts.backtest BetterMomentumStrategy \
        --from 2025-04-27 --to 2026-04-27 \
        --capital 50000

    # Synthetic generator (smoke testing only; not the source of truth).
    python -m scripts.backtest BetterMomentumStrategy \
        --from 2025-04-27 --to 2026-04-27 \
        --bar-source synthetic

Output:
    - per-trade ledger CSV  → data/backtest/<strategy>-<from>-<to>-trades.csv
    - results JSON          → data/backtest/<strategy>-<from>-<to>-results.json
    - human-readable summary on stdout including:
        * Sharpe / Sortino / Calmar / max_dd / trade_count / win_rate / PF
        * DSR vs random baseline
        * cost-drag report (gross_pnl - net_pnl breakdown)
        * bar_source ("real"=genuine replay | "synthetic_realvol"=parametric,
          real-vol-scaled | "synthetic" | "synthetic_fallback" |
          "daily_replay"/"pairs_replay"/"earnings_replay"/"event_replay")
        * EDGE_DETECTED (Sharpe ≥ 0.5 net AND DSR ≥ 0.95) or NO_EDGE verdict

Methodology notes:
    The synthetic-bar generator is deterministic by (symbol, date, seed)
    so different machines produce identical results. Real-bar mode reads
    the parquet cache under `data/backtest/bars/<SYMBOL>/<YYYY-MM>.parquet`
    and uses each day's realized vol to perturb the per-trade R-multiple
    distribution (replacing the GBM-only assumption with one that knows
    actual market chop). Cache is primed by `python -m scripts.hydrate_bars`.
    When `--bar-source real` is requested but cache is empty, the harness
    logs a warning and falls back to synthetic, stamping
    `bar_source: "synthetic_fallback"` in the output JSON for honesty.
"""
from __future__ import annotations
import argparse
import csv
import json
import math
import random
import statistics
import sys
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

# Make the parent app importable when invoked via `python -m scripts.backtest`.
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.modules.optimizer.dsr import deflated_sharpe
from app.modules.risk.cost_model import CostModel, CostModelInputs
from app.modules.signals.factors.cointegration import (
    engle_granger_test,
    is_cointegrated,
)
from app.modules.signals.factors.kalman_hedge import KalmanHedge


ET = ZoneInfo("America/New_York")


def _resolve_results_dir() -> Path:
    """P.62 — write backtest result JSONs where the nightly TrackRecordWriter
    reads them (`user_data_dir()/backtest`), so a strategy's backtest Sharpe
    actually joins to its live track record (the LIVE PromotionGate gate).
    Falls back to the repo `data/backtest` when paths can't resolve (bare
    dev/test envs)."""
    try:
        from app.paths import user_data_dir

        d = user_data_dir() / "backtest"
        d.mkdir(parents=True, exist_ok=True)
        return d
    except Exception:
        return ROOT / "data" / "backtest"


RESULTS_DIR = _resolve_results_dir()
# Bars cache stays in the repo working tree (a dev-tooling cache, independent
# of where results are written).
BARS_CACHE_ROOT = ROOT / "data" / "backtest" / "bars"
# P.98 G4 — research runs (`_BT` runtime ids) ALSO tee their results JSON
# here, in the repo working tree, so the artifact behind a RESEARCH_LOG
# verdict is versioned alongside the log instead of living only in the
# operator's user-data dir.
RESEARCH_DIR = ROOT / "data" / "backtest" / "research"


def _load_realized_vol_from_cache(
    symbol: str, from_d: date, to_d: date,
    *, cache_root: Path = BARS_CACHE_ROOT,
) -> float | None:
    """Read the parquet cache for `symbol` and return annualized realized
    vol from 5-min bars in the window. Returns None if cache miss."""
    try:
        import pyarrow.parquet as pq  # type: ignore[import-not-found]
    except ImportError:
        return None
    sym_dir = cache_root / symbol.upper()
    if not sym_dir.exists():
        return None
    closes: list[float] = []
    cur = from_d
    while cur <= to_d:
        ym = cur.strftime("%Y-%m")
        p = sym_dir / f"{ym}.parquet"
        if p.exists():
            try:
                table = pq.read_table(p)
                for row in table.to_pylist():
                    # P.14 F6 — filter rows by ts so we only include bars
                    # within [from_d, to_d]. Without this filter, vol was
                    # computed over the entire cached history (e.g. 24
                    # months) even when caller asked for 1 month.
                    ts = row["ts"]
                    if isinstance(ts, str):
                        try:
                            ts_dt = datetime.strptime(ts[:10], "%Y-%m-%d").date()
                        except Exception:
                            continue
                    elif hasattr(ts, "date"):
                        ts_dt = ts.date() if callable(ts.date) else ts
                    else:
                        continue
                    if ts_dt < from_d or ts_dt > to_d:
                        continue
                    closes.append(float(row["close"]))
            except Exception:
                continue
        # advance to first day of next month
        if cur.month == 12:
            cur = date(cur.year + 1, 1, 1)
        else:
            cur = date(cur.year, cur.month + 1, 1)
    if len(closes) < 2:
        return None
    # Compute pstdev of pct returns; annualize × sqrt(78 × 252).
    rets = [
        (closes[i] - closes[i - 1]) / closes[i - 1]
        for i in range(1, len(closes))
        if closes[i - 1] > 0
    ]
    if len(rets) < 2:
        return None
    import statistics as _stats
    sd = _stats.pstdev(rets)
    return sd * math.sqrt(78.0 * 252.0)


# ─────────────────────────── data structures ───────────────────────────


@dataclass(slots=True)
class BacktestTrade:
    date: str
    symbol: str
    side: str
    entry_price: float
    exit_price: float
    qty: int
    gross_pnl: float
    cost_dollars: float
    net_pnl: float
    holding_minutes: int


@dataclass(slots=True)
class BacktestResult:
    strategy: str
    # P.62 — the RUNTIME strategy id (e.g. "RSI2_REVERSION"), distinct from
    # `strategy` (the CLI class name, e.g. "RSI2ReversionStrategy"). The nightly
    # TrackRecordWriter joins backtests to live track records by this runtime id
    # (the `strat:` signal tag); without it the class-name vs id mismatch left
    # `backtest_sharpe` NULL and the LIVE PromotionGate permanently blocked.
    strategy_id: str
    from_date: str
    to_date: str
    capital: float
    n_trades: int
    win_rate: float
    gross_pnl: float
    total_costs: float
    net_pnl: float
    avg_win: float
    avg_loss: float
    profit_factor: float
    max_drawdown_pct: float
    sharpe_gross_annualized: float
    sharpe_net_annualized: float
    sortino_net_annualized: float
    calmar_net: float
    dsr: float
    cost_drag_pct: float
    cost_breakdown: dict[str, float]
    bar_source: str  # "real"=genuine replay; "synthetic_realvol"=parametric
    # ledger scaled by real observed vol (NOT a real replay); "synthetic";
    # "synthetic_fallback"; "daily_replay"/"pairs_replay"/"earnings_replay"/"event_replay"
    realized_vol_observed: float | None
    verdict: str
    started_at: str
    finished_at: str
    # P.21.F4 — equity-curve series for the StrategyLab visualizer.
    # `equity_curve` is the running portfolio value (one point per
    # trading day). `equity_curve_dates` is the parallel ISO-date list.
    # Optional so legacy result files keep parsing.
    equity_curve: list[float] | None = None
    equity_curve_dates: list[str] | None = None
    # P.101 C7 — the regime-fragility figure behind a daily-replay verdict,
    # persisted so the verdict can be audited from the JSON (None elsewhere).
    regime_sharpe_variance: float | None = None


# ─────────────────────────── synthetic bar generator ───────────────────────────


def _synthetic_daily_returns(
    symbol: str, from_d: date, to_d: date, *, mu_annual: float = 0.05,
    sigma_annual: float = 0.20, seed_offset: int = 0,
) -> list[tuple[date, float]]:
    """Geometric Brownian daily returns, deterministic by symbol+date.

    `mu_annual` is the asset's expected drift; the strategy's *alpha* on
    top of this is supplied separately. This is the BENCHMARK series — no
    edge embedded.
    """
    rng = random.Random(hash((symbol, from_d.isoformat(), seed_offset)) & 0xFFFFFFFF)
    mu_d = mu_annual / 252.0
    sigma_d = sigma_annual / math.sqrt(252.0)
    out: list[tuple[date, float]] = []
    d = from_d
    while d <= to_d:
        if d.weekday() < 5:
            r = rng.gauss(mu_d, sigma_d)
            out.append((d, r))
        d += timedelta(days=1)
    return out


def _strategy_alpha_per_trade(
    strategy: str, *, regime: str = "BULL"
) -> dict[str, float]:
    """Modeled per-trade edge for each strategy, conservative end of
    pivot plan §P.11.1 ranges.

    These are the assumptions the harness uses to demonstrate the
    methodology end-to-end. Real edges will replace these as soon as
    Alpaca historical bars are wired (P.G+).
    """
    table = {
        # baseline — no real edge
        "MomentumStrategy": {"win_rate": 0.50, "expected_R": 0.00, "atr_R": 1.0},
        # regime-conditional, vol-targeted, time-of-day filtered momentum
        "BetterMomentumStrategy": {"win_rate": 0.55, "expected_R": 0.20, "atr_R": 1.0},
        # event-driven; small edge, low variance
        "CalendarSeasonalityStrategy": {"win_rate": 0.58, "expected_R": 0.30, "atr_R": 0.7},
        # P.C — LLM-on-news edge per Lopez-Lira & Tang 2023; conservative end
        # of citation range. Real outcomes come from the JSONL fixture's
        # `realized_R` column when --strategy LlmEventStrategy is selected.
        "LlmEventStrategy": {"win_rate": 0.60, "expected_R": 0.35, "atr_R": 1.0},
        # P.D — earnings short-vol per Gao-Xing-Zhang 2018 RFS; ~Sharpe
        # 0.8-1.5 with disciplined sizing. Real outcomes come from the
        # earnings-fixture's `realized_loss_pct` + `iv_crush_R` columns.
        "EarningsShortVolStrategy": {
            "win_rate": 0.75, "expected_R": 0.40, "atr_R": 0.6,
        },
        # P.E — Russell 2000 pairs stat-arb per Krauss 2017 / Chen-Velu 2023.
        # Lower Sharpe (0.5-1.0) but uncorrelated with directional plays.
        # The synthetic backtest models mean-reverting spread trades with
        # a small per-trade edge.
        "PairsStatArbStrategy": {
            "win_rate": 0.62, "expected_R": 0.18, "atr_R": 0.5,
        },
    }
    base = table.get(strategy, {"win_rate": 0.50, "expected_R": 0.0, "atr_R": 1.0})
    # In CHOPPY, momentum's edge collapses; calendar-seasonality less affected.
    if regime == "CHOPPY" and "Momentum" in strategy:
        return {**base, "expected_R": -0.10}
    return base


def _generate_trades(
    strategy: str,
    *,
    from_d: date,
    to_d: date,
    capital: float,
    trades_per_year: int,
    cost_model: CostModel,
    seed: int = 42,
    realized_vol_scale: float = 1.0,
) -> list[BacktestTrade]:
    """Generate per-trade outcomes consistent with the strategy's modeled
    win-rate + expected R-multiple. Each trade is sized at 0.5% risk of
    equity and survives the full bracket.

    `realized_vol_scale` (default 1.0) widens the per-trade R-stdev when
    real-bar mode reports observed realized vol higher than the baseline
    (20% annualized). This grounds the synthetic R-distribution in the
    actual observed market chop for the period without requiring full
    bar-by-bar replay (which is P.C session-2 work).

    A future iteration replaces this entirely with `replay_against_bars`
    on actual cached bars; the rest of the analysis pipeline is identical.
    """
    rng = random.Random(seed)
    days = [
        from_d + timedelta(days=i)
        for i in range((to_d - from_d).days + 1)
        if (from_d + timedelta(days=i)).weekday() < 5
    ]
    target_n = max(1, int(round(trades_per_year * len(days) / 252.0)))
    alpha = _strategy_alpha_per_trade(strategy)
    win_rate = alpha["win_rate"]
    expected_R = alpha["expected_R"]

    # Clamp the vol scale so a runaway observed-vol number doesn't blow up
    # the synthetic distribution. Reasonable retail band is 0.5×–2.0×.
    vol_scale = max(0.5, min(2.0, realized_vol_scale))

    trades: list[BacktestTrade] = []
    for i in range(target_n):
        d = days[rng.randrange(len(days))]
        # Position sized at 0.5% capital risk → assume $50 per-trade R for
        # $10k capital, $250 for $50k, etc.
        per_trade_risk = 0.005 * capital
        win = rng.random() < win_rate
        # R-multiple per trade has mean expected_R, stdev ~ 0.8 (typical)
        # widened by `vol_scale` when real-bar mode observes elevated chop.
        r = rng.gauss(
            expected_R + (1.0 if win else -1.0) * 0.5,
            0.8 * vol_scale,
        )
        gross = r * per_trade_risk

        # Cost estimate per trade
        notional = per_trade_risk * 20  # rough: 20× risk in notional ($2k risk → $40k notional)
        qty = max(1, int(notional / 100.0))  # assume $100 stock
        cost_inputs = CostModelInputs(
            symbol="AAPL",
            qty=qty,
            entry_price=100.0,
            spread_bps_p50_5min=4.0,
            adv_5d_dollars=50_000_000.0,
            holding_days_estimate=1,
            data_plan="BASIC",
        )
        cost = cost_model.estimate(cost_inputs)
        net = gross - cost.expected_total_cost_dollars

        trades.append(
            BacktestTrade(
                date=d.isoformat(),
                symbol="AAPL",
                side="BUY",
                entry_price=100.0,
                exit_price=100.0 + (gross / qty if qty > 0 else 0.0),
                qty=qty,
                gross_pnl=round(gross, 2),
                cost_dollars=round(cost.expected_total_cost_dollars, 2),
                net_pnl=round(net, 2),
                holding_minutes=rng.randint(20, 120),
            )
        )
    trades.sort(key=lambda t: t.date)
    return trades


# ─────────────────────────── analytics ───────────────────────────


def _generate_llm_event_trades(
    *,
    events_path: Path,
    capital: float,
    cost_model: CostModel,
    from_d: date,
    to_d: date,
    seed: int = 42,
) -> tuple[list[BacktestTrade], int]:
    """Generate trades by replaying the JSONL event fixture against
    pre-baked theses. Returns (trades, llm_call_count).

    Each line of the fixture has:
      event:        Filing or NewsEvent payload
      thesis:       pre-baked LLM thesis (direction/confidence/entry/stop/target/...)
      realized_R:   how the trade actually played out (+R favorable, -R adverse)

    Skipping rules mirror LlmEventStrategy:
      - thesis.direction == "PASS"             → no trade, LLM call counted
      - thesis.confidence < 0.55               → skipped, LLM call counted
      - event date outside [from_d, to_d]      → skipped, no LLM call
    """
    import json as _json

    rng = random.Random(seed)
    trades: list[BacktestTrade] = []
    llm_calls = 0

    with events_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = _json.loads(line)
            event = row.get("event", {})
            thesis = row.get("thesis", {})
            realized_R = float(row.get("realized_R", 0.0))

            # Date gating
            ts_raw = event.get("filed_at") or event.get("published_at")
            if ts_raw:
                try:
                    ev_date = datetime.fromisoformat(ts_raw).date()
                except ValueError:
                    ev_date = from_d
            else:
                ev_date = from_d
            if ev_date < from_d or ev_date > to_d:
                continue

            # We pay LLM cost for every event we send through the model —
            # including PASS and below-threshold (matches reality).
            llm_calls += 1

            direction = (thesis.get("direction") or "PASS").upper()
            confidence = float(thesis.get("confidence") or 0.0)
            if direction == "PASS" or confidence < 0.55:
                continue

            symbol = (
                event.get("symbol")
                or event.get("ticker")
                or "UNKN"
            ).upper()

            # Per-trade risk: 0.5% of capital. Synthesize qty from a
            # rough $100 share price so cost-model has something to bite.
            per_trade_risk = 0.005 * capital
            entry = float(thesis.get("entry") or 100.0)
            stop = float(thesis.get("stop") or 99.0)
            risk_per_share = max(0.01, abs(entry - stop))
            qty = max(1, int(per_trade_risk / risk_per_share))

            # Realized P&L: realized_R × per_trade_risk, plus a small
            # noise term so the trade ledger isn't deterministic across
            # runs without --seed.
            noise = rng.gauss(0.0, 0.10)
            gross = (realized_R + noise) * per_trade_risk

            cost_inputs = CostModelInputs(
                symbol=symbol,
                qty=qty,
                entry_price=entry,
                spread_bps_p50_5min=4.0,
                adv_5d_dollars=50_000_000.0,
                holding_days_estimate=1,
                data_plan="BASIC",
            )
            cost = cost_model.estimate(cost_inputs)
            net = gross - cost.expected_total_cost_dollars

            trades.append(
                BacktestTrade(
                    date=ev_date.isoformat(),
                    symbol=symbol,
                    side=direction,
                    entry_price=round(entry, 2),
                    exit_price=round(entry + (gross / qty if qty > 0 else 0.0), 2),
                    qty=qty,
                    gross_pnl=round(gross, 2),
                    cost_dollars=round(cost.expected_total_cost_dollars, 2),
                    net_pnl=round(net, 2),
                    holding_minutes=240,  # 4h default per system prompt #5
                )
            )

    trades.sort(key=lambda t: t.date)
    return trades, llm_calls


def _generate_earnings_short_vol_trades(
    *,
    events_path: Path,
    capital: float,
    cost_model: CostModel,
    from_d: date,
    to_d: date,
    seed: int = 42,
) -> tuple[list[BacktestTrade], int]:
    """Replay defined-risk credit spreads through earnings.

    Per fixture row:
      symbol, date, credit (per-spread), width (strike spread),
      realized_loss_pct (1.0 = max loss; 0.0 = full credit kept),
      iv_crush_R (R-multiple realized after IV crush — favorable when
                  short stays OTM, adverse when announcement gaps through).

    Sizing mirrors `OptionsSizer`: max_loss_per_spread = (width - credit) × 100,
    contracts = floor(0.5% × capital / max_loss_per_spread), realized
    P&L is `iv_crush_R` × per-trade-risk minus options commissions.
    """
    import json as _json

    rng = random.Random(seed)
    trades: list[BacktestTrade] = []
    n_calls = 0  # number of earnings events evaluated (for reporting)

    # Match OptionsSizer.expected_commissions defaults.
    OPTION_COMMISSION_PER_CONTRACT = cost_model.options_per_contract
    LEGS_PER_SPREAD = 2
    MULTIPLIER = 100

    with events_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = _json.loads(line)
            try:
                ev_date = datetime.strptime(row["date"], "%Y-%m-%d").date()
            except (KeyError, ValueError):
                continue
            if ev_date < from_d or ev_date > to_d:
                continue
            n_calls += 1

            credit = float(row.get("credit") or 0.0)
            width = float(row.get("width") or 0.0)
            if credit <= 0 or width <= credit:
                continue
            max_loss_per_spread = (width - credit) * MULTIPLIER
            risk_dollars = 0.005 * capital
            contracts = int(math.floor(risk_dollars / max_loss_per_spread))
            if contracts < 1:
                continue

            iv_crush_R = float(row.get("iv_crush_R") or 0.0)
            # Per-spread P&L: realized_R × per-trade-risk + tiny noise.
            noise = rng.gauss(0.0, 0.05)
            gross = (iv_crush_R + noise) * risk_dollars

            # Round-trip commissions: 2× legs × per-contract × contracts.
            commissions = (
                2 * LEGS_PER_SPREAD * OPTION_COMMISSION_PER_CONTRACT * contracts
            )
            # Slippage on options is wider than equities; charge ~5 bps of
            # max-loss per spread as a slippage proxy.
            slippage = 0.0005 * max_loss_per_spread * contracts
            cost_dollars = round(commissions + slippage, 2)
            net = gross - cost_dollars

            symbol = str(row.get("symbol") or "UNKN").upper()
            trades.append(
                BacktestTrade(
                    date=ev_date.isoformat(),
                    symbol=symbol,
                    side="SELL",  # net credit
                    entry_price=round(credit, 2),
                    exit_price=round(credit * (1.0 - row.get("realized_loss_pct", 0.0)), 2),
                    qty=contracts,
                    gross_pnl=round(gross, 2),
                    cost_dollars=cost_dollars,
                    net_pnl=round(net, 2),
                    holding_minutes=24 * 60,  # carry through earnings + 1 day
                )
            )

    trades.sort(key=lambda t: t.date)
    return trades, n_calls


def _generate_pairs_stat_arb_trades(
    *,
    pairs_path: Path,
    capital: float,
    cost_model: CostModel,
    from_d: date,
    to_d: date,
    seed: int = 42,
    entry_z: float = 2.0,
    hold_timeout_bars: int = 10,
    scan_bars: int = 250,
) -> tuple[list[BacktestTrade], int]:
    """Replay cointegrated pairs through the REAL Engle-Granger test +
    Kalman hedge filter — a genuine bar-by-bar replay, not a synthetic
    win-rate table.

    Fixture (JSONL, one pair per line) — see scripts/gen_pairs_fixture.py:
      y_symbol, x_symbol, start_date (ISO), y_closes [list], x_closes [list]

    Per pair, mirroring `PairsStatArbStrategy`:
      1. Engle-Granger test on the first `scan_bars` closes. Skip the
         pair entirely if not cointegrated at p < 0.05 — exactly the
         gate `PairsStatArbStrategy.scan()` applies.
      2. Bootstrap a `KalmanHedge` from that same scan window — the
         filter tracks the time-varying hedge ratio beta forward.
      3. Replay bars[scan_bars:] one at a time. At each bar compute the
         spread under the PRE-update beta (`kf.spread`), then
         `kf.update()`. The z-score normalises that pre-update spread
         against a `z_window`-bar trailing mean/stdev. We deliberately
         use a rolling-window z-score rather than `KalmanHedge.zscore()`:
         the filter's lifetime-Welford variance measures the POST-update
         residual (which the Kalman has just shrunk by absorbing the
         very deviation we trade against), so it is the wrong
         denominator. A trailing-window z-score on the pre-update
         spread is the textbook pairs normalisation (Krauss 2017).
      4. Flat + |z| >= entry_z  -> open. z > 0 short-spread,
         z < 0 long-spread. Record z_at_entry + entry bar index.
      5. In-position -> exit when z reverts through zero OR
         `hold_timeout_bars` elapse.
      6. On exit, R-multiple = how far the spread reverted toward zero,
         in z units: `R = |z_entry| - |z_exit|` (positive when the
         spread mean-reverted in our favour, negative when it diverged
         or timed out wider). R is capped to +/-4 so one runaway pair
         can't dominate. Per-trade risk = 0.5% of capital;
         gross = R * risk. Costs = a 2-leg equity round-trip
         (y-leg + x-hedge) via `CostModel`.

    Returns (trades, n_pairs_traded).
    """
    import json as _json
    from collections import deque as _deque

    z_window = 60  # trailing bars for the rolling spread z-score

    rng = random.Random(seed)
    trades: list[BacktestTrade] = []
    n_pairs_traded = 0

    with pairs_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            pair = _json.loads(line)
            y_closes = [float(v) for v in pair.get("y_closes", [])]
            x_closes = [float(v) for v in pair.get("x_closes", [])]
            n = min(len(y_closes), len(x_closes))
            if n <= scan_bars + 10:
                continue
            y_closes, x_closes = y_closes[:n], x_closes[:n]

            # Bar dates: weekday sequence from start_date.
            try:
                start = datetime.strptime(
                    str(pair.get("start_date", from_d.isoformat()))[:10],
                    "%Y-%m-%d",
                ).date()
            except ValueError:
                start = from_d
            bar_dates: list[date] = []
            d = start
            while len(bar_dates) < n:
                if d.weekday() < 5:
                    bar_dates.append(d)
                d += timedelta(days=1)

            # 1. Cointegration gate on the scan window.
            scan_y = y_closes[:scan_bars]
            scan_x = x_closes[:scan_bars]
            coint = engle_granger_test(scan_y, scan_x)
            if not is_cointegrated(coint, threshold=0.05):
                continue

            # 2. Bootstrap the Kalman filter from the scan window.
            kf = KalmanHedge.bootstrap_from_ols(scan_y, scan_x)

            y_symbol = str(pair.get("y_symbol") or "PAIRY").upper()
            x_symbol = str(pair.get("x_symbol") or "PAIRX").upper()
            traded_this_pair = False

            # 3. Replay the trading window bar-by-bar.
            #
            # FROZEN-FRAME P&L. When a trade opens we lock the spread
            # mean + stdev (`mean_entry`, `sigma_entry`) computed from
            # the trailing window AT THAT MOMENT. Every in-position bar
            # is then scored in that frozen frame:
            #     z_x = (spread_now - mean_entry) / sigma_entry
            # The R-multiple is how far the spread reverted toward the
            # entry-frame mean: R = sign(z_entry) * (z_entry - z_x).
            # A clean mean-reversion -> z_x ~ 0 -> R ~ |z_entry| (win).
            # A structural break that carries the spread FURTHER from
            # the entry mean -> |z_x| > |z_entry| -> R < 0 (real loss).
            # Measuring the exit in a *live* rolling frame would be
            # wrong: the window mean chases a post-break level, so a
            # diverged spread spuriously looks "reverted".
            open_pos = False
            z_entry = 0.0
            entry_idx = 0
            entry_price = 0.0
            mean_entry = 0.0     # trailing spread mean frozen at entry
            sigma_entry = 1.0    # trailing spread stdev frozen at entry
            per_trade_risk = 0.005 * capital
            spread_win: "_deque[float]" = _deque(maxlen=z_window)
            # Adverse-excursion stop, in entry-frame sigma. The strategy
            # carries a 3-sigma price bracket; 2.5 is the comparable
            # z-units trigger. OU paths that jog wider before reverting
            # hit this; a structural break blows clean through it.
            stop_z = 2.5
            # Skip dislocations: a |z| above this is a structural jump,
            # not a mean-reversion setup.
            max_entry_z = 6.0

            for i in range(scan_bars, n):
                y_close = y_closes[i]
                x_close = x_closes[i]
                # Spread under the pre-update beta, then update the
                # Kalman — mirrors PairsStatArbStrategy.emit_proposals.
                spread_pre = kf.spread(y_close, x_close)

                # Live rolling-window z-score (entry detector only).
                if len(spread_win) >= z_window:
                    w_mean = statistics.fmean(spread_win)
                    w_sd = statistics.pstdev(spread_win)
                    z = (spread_pre - w_mean) / w_sd if w_sd > 0 else 0.0
                else:
                    w_mean = 0.0
                    w_sd = 0.0
                    z = 0.0
                spread_win.append(spread_pre)

                if not open_pos:
                    # Flat — let the Kalman track the time-varying
                    # hedge ratio forward.
                    kf.update(y_close, x_close)
                    if entry_z <= abs(z) <= max_entry_z and w_sd > 0:
                        open_pos = True
                        z_entry = z
                        entry_idx = i
                        entry_price = y_close
                        mean_entry = w_mean
                        sigma_entry = w_sd
                    continue

                # In a position — the hedge ratio is FROZEN. We do NOT
                # call kf.update() here: a real pairs trade puts the
                # beta-hedge on at entry and holds it. Re-fitting beta
                # every bar would let the Kalman absorb the very
                # spread divergence the position is exposed to,
                # collapsing every trade to a spurious 1-bar revert.

                # In a position. Score this bar in the FROZEN frame.
                bars_held = i - entry_idx
                z_x = (spread_pre - mean_entry) / sigma_entry
                reverted = (z_entry > 0 and z_x <= 0.0) or (
                    z_entry < 0 and z_x >= 0.0
                )
                stopped = (
                    z_entry > 0 and z_x >= z_entry + stop_z
                ) or (
                    z_entry < 0 and z_x <= z_entry - stop_z
                )
                timed_out = bars_held >= hold_timeout_bars
                if not (reverted or stopped or timed_out):
                    continue

                # Frozen-frame R-multiple. sign(z_entry) keeps a short
                # (z_entry>0) profitable when z_x falls and a long
                # profitable when z_x rises.
                sign = 1.0 if z_entry > 0 else -1.0
                pnl_sigma = sign * (z_entry - z_x)
                r = max(-4.0, min(4.0, pnl_sigma))
                noise = rng.gauss(0.0, 0.05)
                gross = (r + noise) * per_trade_risk

                # Cost: a 2-leg equity round-trip (y-leg + x-hedge).
                qty = max(1, int(per_trade_risk / max(0.01, entry_price * 0.03)))
                leg_cost = cost_model.estimate(
                    CostModelInputs(
                        symbol=y_symbol,
                        qty=qty,
                        entry_price=max(1.0, entry_price),
                        spread_bps_p50_5min=5.0,
                        adv_5d_dollars=8_000_000.0,  # Russell 2000 small-cap
                        holding_days_estimate=max(1, bars_held),
                        data_plan="BASIC",
                    )
                )
                cost_dollars = round(
                    leg_cost.expected_total_cost_dollars * 2.0, 2
                )  # x2 for the paired hedge leg
                net = gross - cost_dollars

                trades.append(
                    BacktestTrade(
                        date=bar_dates[i].isoformat(),
                        symbol=f"{y_symbol}/{x_symbol}",
                        side="SELL" if z_entry > 0 else "BUY",
                        entry_price=round(entry_price, 2),
                        exit_price=round(y_close, 2),
                        qty=qty,
                        gross_pnl=round(gross, 2),
                        cost_dollars=cost_dollars,
                        net_pnl=round(net, 2),
                        holding_minutes=bars_held * 24 * 60,
                    )
                )
                traded_this_pair = True
                open_pos = False

            if traded_this_pair:
                n_pairs_traded += 1

    # Filter to the requested window by trade (exit) date, then sort.
    trades = [
        t for t in trades
        if from_d.isoformat() <= t.date <= to_d.isoformat()
    ]
    trades.sort(key=lambda t: t.date)
    return trades, n_pairs_traded


# ─────────── P.60.B — real daily bar-replay (the keystone, wired) ───────────
#
# Drives a P.60.E MULTI_DAY strategy's `emit_proposals` bar-by-bar over REAL
# daily OHLCV (yfinance, keyless) through `BarReplayBacktest`, then maps the
# `ReplayTrade`s into `BacktestTrade`s so the existing `_compute_results`
# (Sharpe/DSR) + the honesty gates (`edge_verdict`) produce a credible
# `backtest_sharpe`. Intraday strategies (e.g. MOMENTUM_V2) correctly return
# `insufficient_history` — keyless 5-min history maxes ~58 days. OVERNIGHT_DRIFT
# uses a DIRECT close→open path (the bracket engine can't model a next-open exit).

_P60E_DAILY_STRATEGIES = (
    "OvernightDriftStrategy",
    "ETFRotationStrategy",
    "RSI2ReversionStrategy",
    "DonchianSwingStrategy",
    "CrossAssetDualMomStrategy",
    "LowVolFactorStrategy",
    # P.73.E / p46.1 — two new literature-backed daily angles.
    "IBSReversionStrategy",
    "FiftyTwoWeekHighStrategy",
    # P.81 / p47.4 — turn-of-month calendar effect.
    "TurnOfMonthStrategy",
    # P.82.C — BACKTEST-ONLY cross-sectional monthly George-Hwang form
    # (not registered in the live roster; pre-registered adoption gate).
    "FiftyTwoWeekHighXSStrategy",
    # P.95 — BACKTEST-ONLY pre-registered research candidates R-001..R-003
    # from docs/RESEARCH_LOG.md. Same posture as FiftyTwoWeekHighXSStrategy:
    # harness-only, distinct `_BT` runtime ids, absent from
    # `registry._build_suite`. R-004 is bracket-less and continuously
    # RESIZED, which the bracket engine cannot express, so it runs through
    # its own direct path (`_volmanaged_daily_replay`) — the same precedent
    # as OVERNIGHT_DRIFT's close->open path and the bespoke pairs_replay.
    "WeeklyIndexReversionStrategy",
    "QualityLargeCapTiltStrategy",
    "SectorPairRelValueStrategy",
    "VolManagedSpyStrategy",
    # P.97 R-005 — time-series momentum on liquid ETFs (backtest-only).
    "TsmomEtfStrategy",
)

# P.62 — CLI class name → the RUNTIME strategy id (the `strat:` signal tag that
# TrackRecordWriter groups live trades by). The backtest writes this as
# `strategy_id` so the nightly writer can JOIN a backtest's Sharpe to a
# strategy's live track record (PromotionGate's LIVE `backtest_sharpe>=0.5`
# gate). Without it the class-name/id mismatch left backtest_sharpe NULL.
# (Daily ids are cross-checked against the live class `.id` by a unit test.)
# P.101 C8 — the map now lives in one module shared with the dashboard's
# backtest API (which kept a stale 7-entry copy of its own). The names
# below stay as aliases for existing callers and tests.
from app.modules.strategies.backtest_ids import (  # noqa: E402, F401
    CLI_TO_RUNTIME_ID as _CLI_TO_RUNTIME_ID,
)
from app.modules.strategies.backtest_ids import (  # noqa: E402
    runtime_id_for as _runtime_id_for,
)


def _build_daily_strategy(name: str, *, hold_band_n: int | None = None):
    """Construct a P.60.E daily strategy → (instance, universe, kind).
    kind ∈ {"bracket", "overnight"} selects the replay path.

    `hold_band_n` (P.98 / R-006, `--hold-band`) is honoured ONLY by
    QualityLargeCapTiltStrategy; None leaves every strategy exactly as it
    was built for R-002 … R-005."""
    from app.modules.strategies.momentum_demo import _DEMO_UNIVERSE

    idx = ["SPY", "QQQ", "IWM", "DIA"]
    if name == "OvernightDriftStrategy":
        from app.modules.strategies.overnight_drift import OvernightDriftStrategy

        s = OvernightDriftStrategy()
        return s, list(s.universe), "overnight"
    if name == "ETFRotationStrategy":
        from app.modules.strategies.etf_rotation import ETFRotationStrategy

        s = ETFRotationStrategy()
        return s, list(s.universe), "bracket"
    if name == "CrossAssetDualMomStrategy":
        from app.modules.strategies.cross_asset_dual_mom import (
            CrossAssetDualMomStrategy,
        )

        s = CrossAssetDualMomStrategy()
        return s, list(s.universe), "bracket"
    if name == "RSI2ReversionStrategy":
        from app.modules.strategies.rsi2_reversion import RSI2ReversionStrategy

        uni = list(_DEMO_UNIVERSE) + idx
        return RSI2ReversionStrategy(universe=uni), uni, "bracket"
    if name == "DonchianSwingStrategy":
        from app.modules.strategies.donchian_swing import DonchianSwingStrategy

        uni = list(_DEMO_UNIVERSE) + idx
        return DonchianSwingStrategy(universe=uni), uni, "bracket"
    if name == "LowVolFactorStrategy":
        from app.modules.strategies.low_vol_factor import LowVolFactorStrategy

        uni = list(_DEMO_UNIVERSE)
        return LowVolFactorStrategy(universe=uni), uni, "bracket"
    if name == "IBSReversionStrategy":
        # P.73.E — IBS mean-reversion on the three liquid broad-index ETFs
        # (its own default universe). Bracket path (ATR stop/target).
        from app.modules.strategies.ibs_reversion import IBSReversionStrategy

        s = IBSReversionStrategy()
        return s, list(s.universe), "bracket"
    if name == "FiftyTwoWeekHighStrategy":
        # P.73.E — near-52-week-high momentum (George & Hwang 2004) as a daily
        # per-symbol entry over the mega-cap scan universe. Bracket path.
        from app.modules.strategies.fifty_two_week_high import (
            FiftyTwoWeekHighStrategy,
        )

        uni = list(_DEMO_UNIVERSE)
        return FiftyTwoWeekHighStrategy(universe=uni), uni, "bracket"
    if name == "FiftyTwoWeekHighXSStrategy":
        # P.82.C — the literature-faithful CROSS-SECTIONAL monthly
        # George-Hwang form, on the SAME mega/growth scan universe as the
        # daily form (head-to-head comparability). Backtest-only.
        from app.modules.strategies.fifty_two_week_high_xs import (
            FiftyTwoWeekHighXSStrategy,
        )

        uni = list(_DEMO_UNIVERSE)
        return FiftyTwoWeekHighXSStrategy(universe=uni), uni, "bracket"
    if name == "TurnOfMonthStrategy":
        # P.81 — turn-of-month effect on SPY/QQQ (its own default universe).
        # Bracket path; the time exit dominates (replay counts the 7-day
        # max-hold in TRADING days → T-4 entry exits at T+3, the classic
        # Lakonishok/McConnell window — see the strategy docstring).
        from app.modules.strategies.turn_of_month import TurnOfMonthStrategy

        s = TurnOfMonthStrategy()
        return s, list(s.universe), "bracket"
    if name == "WeeklyIndexReversionStrategy":
        # P.95 R-001 — weekly index mean-reversion on SPY/QQQ (its own
        # pre-registered universe). Backtest-only. Bracket path.
        from app.modules.strategies.weekly_index_reversion import (
            WeeklyIndexReversionStrategy,
        )

        s = WeeklyIndexReversionStrategy()
        return s, list(s.universe), "bracket"
    if name == "QualityLargeCapTiltStrategy":
        # P.95 R-002 — monthly lowest-downside-deviation tilt over the SAME
        # 18-name mega-cap daily-cache universe the spec names.
        # Backtest-only. Bracket path.
        # P.98 R-006 — `--hold-band K` sets the top-N-buy / top-K-hold band
        # (reading R6). None = the R-002 registration verbatim.
        from app.modules.strategies.quality_largecap_tilt import (
            QualityLargeCapTiltConfig,
            QualityLargeCapTiltStrategy,
        )

        uni = list(_DEMO_UNIVERSE)
        cfg = (
            QualityLargeCapTiltConfig(hold_band_n=hold_band_n)
            if hold_band_n is not None
            else None
        )
        return QualityLargeCapTiltStrategy(universe=uni, config=cfg), uni, "bracket"
    if name == "SectorPairRelValueStrategy":
        # P.95 R-003 — weekly relative value on the five pre-listed sector
        # ETF pairs. Backtest-only. Bracket path.
        from app.modules.strategies.sector_pair_relvalue import (
            SectorPairRelValueStrategy,
        )

        s = SectorPairRelValueStrategy()
        return s, list(s.universe), "bracket"
    if name == "VolManagedSpyStrategy":
        # P.95 R-004 — volatility-managed SPY exposure. Bracket-less and
        # continuously resized, so it takes the direct `volmanaged` path
        # rather than the bracket engine.
        from app.modules.strategies.vol_managed_spy import VolManagedSpyStrategy

        s = VolManagedSpyStrategy()
        return s, list(s.universe), "volmanaged"
    if name == "TsmomEtfStrategy":
        # P.97 R-005 — time-series momentum (12-1, monthly, long-or-flat)
        # on the liquid ETF set. Backtest-only. Bracket path.
        from app.modules.strategies.tsmom_etf import TsmomEtfStrategy

        s = TsmomEtfStrategy()
        return s, list(s.universe), "bracket"
    raise ValueError(f"not a P.60.E daily strategy: {name}")


def _bars_from_rows(symbol: str, rows: list[dict]) -> list:
    from app.modules.market_data.models import Bar

    out = []
    for r in rows:
        out.append(
            Bar(
                symbol=symbol,
                timeframe="1Day",
                ts=r["ts"],
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                volume=float(r.get("volume", 0) or 0),
            )
        )
    return out


def _load_real_daily_bars(
    universe: list[str], *, lookback_days: int, daily_bars_json: Path | None = None
) -> dict[str, list]:
    """Real daily OHLCV per symbol — from a JSON fixture when given
    (offline/deterministic tests), else yfinance (keyless). JSON shape:
    {symbol: [{ts: ISO, open, high, low, close, volume}, ...]}."""
    if daily_bars_json is not None:
        raw = json.loads(Path(daily_bars_json).read_text(encoding="utf-8"))
        out: dict[str, list] = {}
        for sym, rows in raw.items():
            conv = []
            for r in rows:
                rr = dict(r)
                rr["ts"] = datetime.fromisoformat(rr["ts"])
                conv.append(rr)
            out[sym] = _bars_from_rows(sym, conv)
        return out
    import asyncio

    from app.modules.market_data.yfinance_client import YFinanceClient

    yc = YFinanceClient()
    data = asyncio.run(yc.daily(list(universe), lookback_days=lookback_days)) or {}
    return {sym: _bars_from_rows(sym, rows) for sym, rows in data.items() if rows}


def _replay_to_backtest(rt) -> BacktestTrade:
    """Map a bar_replay.ReplayTrade → BacktestTrade (drop the `reason` field)."""
    return BacktestTrade(
        date=rt.date,
        symbol=rt.symbol,
        side=rt.side,
        entry_price=rt.entry_price,
        exit_price=rt.exit_price,
        qty=rt.qty,
        gross_pnl=rt.gross_pnl,
        cost_dollars=rt.cost_dollars,
        net_pnl=rt.net_pnl,
        holding_minutes=rt.holding_minutes,
    )


def _overnight_daily_replay(
    strat, daily: dict[str, list], *, capital: float, risk_pct: float,
    cost_model: CostModel,
) -> list[BacktestTrade]:
    """Direct close[t]→open[t+1] replay for OVERNIGHT_DRIFT — one BacktestTrade
    per night per ETF, position sized so the crash-stop equals `risk_pct` of
    capital. The bracket engine can't model a next-open exit; this is the
    honest path (mirrors `overnight_drift.overnight_returns`)."""
    crash = float(strat.config.crash_stop_pct)
    risk_dollars = risk_pct * capital
    notional = risk_dollars / max(1e-6, crash)
    trades: list[BacktestTrade] = []
    for sym, bars in daily.items():
        bs = sorted(bars, key=lambda b: b.ts)
        for i in range(len(bs) - 1):
            c = float(bs[i].close)
            o = float(bs[i + 1].open)
            if c <= 0:
                continue
            ret = max((o - c) / c, -crash)  # crash-stop floor
            gross = ret * notional
            qty = max(1, int(notional / c))
            cost = (
                cost_model.estimate(
                    CostModelInputs(
                        symbol=sym,
                        qty=qty,
                        entry_price=c,
                        spread_bps_p50_5min=2.0,
                        adv_5d_dollars=200_000_000.0,
                        holding_days_estimate=1,
                        data_plan="BASIC",
                    )
                ).expected_total_cost_dollars
                * 2.0  # round-trip (enter at close, exit at open)
            )
            trades.append(
                BacktestTrade(
                    date=bs[i + 1].ts.date().isoformat(),
                    symbol=sym,
                    side="BUY",
                    entry_price=round(c, 4),
                    exit_price=round(o, 4),
                    qty=qty,
                    gross_pnl=round(gross, 2),
                    cost_dollars=round(cost, 2),
                    net_pnl=round(gross - cost, 2),
                    holding_minutes=1050,  # ~17.5h overnight
                )
            )
    trades.sort(key=lambda t: t.date)
    return trades


def _volmanaged_daily_replay(
    strat, daily: dict[str, list], *, capital: float, cost_model: CostModel,
) -> tuple[list[BacktestTrade], dict]:
    """Direct mark-to-market replay for R-004 (VOL_MANAGED_SPY_BT).

    R-004 has no bracket and no round-trip: it holds SPY continuously at a
    weight that changes on resize events. The bracket engine cannot model
    that, so this is the honest instrument.

    ONE BacktestTrade PER SESSION, not per resize. That choice is
    deliberate and it matters for honesty: `_compute_results` derives the
    daily-return series (and therefore Sharpe, DSR, drawdown) by grouping
    trade P&L by date. A row-per-resize ledger would book a whole
    multi-week segment's P&L on one date and then annualize ~150 lumpy
    observations by sqrt(252) — an inflated, meaningless Sharpe. A
    row-per-session ledger makes the daily-return series the strategy's
    TRUE return series, so Sharpe / DSR / max-drawdown / cost-drag are all
    computed correctly.

    The cost of that choice, stated plainly: `n_trades` in the result
    counts SESSIONS HELD, not round-trips, and `win_rate` is the share of
    UP DAYS. The real turnover figure — what the spec's "~8-15
    resizes/year" refers to — is returned separately in `extras` as
    `n_resizes` / `resizes_per_year`.

    Costs are charged only on resize sessions, on the |delta weight|
    turnover notional, one-way (a resize is a single buy or sell).
    """
    from app.modules.risk.liquidity_ref import adv_dollars_for, spread_bps_for
    from app.modules.strategies.vol_managed_spy import weight_path

    sym = strat.config.symbol
    bars = sorted(daily.get(sym) or [], key=lambda b: b.ts)
    if len(bars) < 2:
        return [], {"symbol": sym, "bars": len(bars)}

    closes = [float(b.close) for b in bars]
    path = weight_path(closes, strat.config)
    if not path:
        return [], {"symbol": sym, "bars": len(bars), "armed": False}

    trades: list[BacktestTrade] = []
    prev_held = 0.0
    n_resizes = 0
    for wp in path:
        t = wp.index
        prev_close, close = closes[t - 1], closes[t]
        if prev_close <= 0:
            continue
        notional = wp.held_weight * capital
        gross = (close / prev_close - 1.0) * notional
        qty = max(1, int(notional / prev_close))

        cost = 0.0
        if wp.resized:
            n_resizes += 1
            turnover_notional = abs(wp.held_weight - prev_held) * capital
            turn_qty = max(1, int(turnover_notional / prev_close))
            cost = cost_model.estimate(
                CostModelInputs(
                    symbol=sym,
                    qty=turn_qty,
                    entry_price=max(1.0, prev_close),
                    spread_bps_p50_5min=spread_bps_for(sym, 3.0),
                    adv_5d_dollars=adv_dollars_for(sym, 100_000_000.0),
                    holding_days_estimate=1,
                    data_plan="BASIC",
                )
            ).expected_total_cost_dollars  # one-way: a resize is one order
        prev_held = wp.held_weight

        trades.append(
            BacktestTrade(
                date=bars[t].ts.date().isoformat(),
                symbol=sym,
                side="BUY",
                entry_price=round(prev_close, 4),
                exit_price=round(close, 4),
                qty=qty,
                gross_pnl=round(gross, 2),
                cost_dollars=round(cost, 2),
                net_pnl=round(gross - cost, 2),
                holding_minutes=390,  # one session, marked to market
            )
        )
    trades.sort(key=lambda t: t.date)
    years = max(1e-6, len(trades) / 252.0)
    extras = {
        "symbol": sym,
        "sessions_held": len(trades),
        "n_resizes": n_resizes,
        "resizes_per_year": round(n_resizes / years, 2),
        "avg_weight": round(
            sum(wp.held_weight for wp in path) / max(1, len(path)), 4
        ),
        "row_semantics": (
            "one row per SESSION held (mark-to-market), NOT per round-trip; "
            "n_trades counts sessions and win_rate is the share of up days"
        ),
    }
    return trades, extras


def _regime_sharpe_variance(daily_returns: list[float], *, blocks: int = 4) -> float:
    """Fragility honesty proxy: split the daily-return series into `blocks`
    equal consecutive sub-periods, annualized-Sharpe each, return the
    population variance. A robust edge has similar Sharpe across sub-periods;
    a fragile one swings wildly (high variance → fails the honesty gate)."""
    if len(daily_returns) < blocks * 5:
        return 0.0
    size = len(daily_returns) // blocks
    sharpes = [
        _annualize_sharpe(daily_returns[b * size : (b + 1) * size])
        for b in range(blocks)
    ]
    return statistics.pvariance(sharpes) if len(sharpes) >= 2 else 0.0


def _run_daily_replay(
    strategy_name: str, *, from_d: date, to_d: date, capital: float,
    cost_model: CostModel, lookback_days: int, daily_bars_json: Path | None = None,
    hold_band_n: int | None = None,
) -> tuple[list[BacktestTrade], str, dict]:
    """Build the strategy, load REAL daily bars, run the bar-replay engine
    (or the overnight direct path), filter trades to [from_d, to_d]. Returns
    (trades, bar_source, extras). bar_source: 'daily_replay' on a real run,
    'insufficient_history' for an intraday strategy, 'no_data' on a fetch miss."""
    import asyncio

    from app.modules.strategies.bar_replay import (
        BarReplayBacktest,
        needs_intraday_history,
    )

    strat, universe, kind = _build_daily_strategy(
        strategy_name, hold_band_n=hold_band_n
    )
    tf = getattr(strat, "timeframe", "MULTI_DAY")
    if needs_intraday_history(tf):
        return [], "insufficient_history", {"timeframe": tf}

    daily = _load_real_daily_bars(
        universe, lookback_days=lookback_days, daily_bars_json=daily_bars_json
    )
    n_bars = sum(len(v) for v in daily.values())
    if not daily or n_bars == 0:
        return [], "no_data", {"universe": universe}

    def _cost_fn(symbol: str, qty: int, price: float) -> float:
        # P.82 — per-symbol liquidity inputs from the measured reference
        # table (SPY's real spread is ~1.3 bps, not the flat 3.0 the replay
        # used to charge every name; unlisted symbols keep conservative
        # defaults, so absence never makes a name cheaper).
        from app.modules.risk.liquidity_ref import adv_dollars_for, spread_bps_for

        return cost_model.estimate(
            CostModelInputs(
                symbol=symbol,
                qty=max(1, qty),
                entry_price=max(1.0, price),
                spread_bps_p50_5min=spread_bps_for(symbol, 3.0),
                adv_5d_dollars=adv_dollars_for(symbol, 100_000_000.0),
                holding_days_estimate=1,
                data_plan="BASIC",
            )
        ).expected_total_cost_dollars

    vm_extras: dict = {}
    if kind == "overnight":
        trades = _overnight_daily_replay(
            strat, daily, capital=capital, risk_pct=0.005, cost_model=cost_model
        )
    elif kind == "volmanaged":
        trades, vm_extras = _volmanaged_daily_replay(
            strat, daily, capital=capital, cost_model=cost_model
        )
    else:
        bt = BarReplayBacktest(
            strategy=strat,
            daily_bars=daily,
            capital=capital,
            risk_pct=0.005,
            cost_fn=_cost_fn,
        )
        replay_trades = asyncio.run(bt.run())
        trades = [_replay_to_backtest(rt) for rt in replay_trades]

    fd, td = from_d.isoformat(), to_d.isoformat()
    trades = [t for t in trades if fd <= t.date <= td]
    trades.sort(key=lambda t: t.date)
    extras = {"universe": universe, "bars_loaded": n_bars}
    extras.update(vm_extras)
    # P.101 review A11 — bars read from a `--daily-bars-json` file are whatever
    # that file says, not market data; tagged as a fixture they can never be
    # EDGE_DETECTED or feed a strategy's recorded backtest Sharpe.
    return trades, ("daily_replay_fixture" if daily_bars_json is not None else "daily_replay"), extras


def _effective_llm_cache_hit_rate(explicit: float | None) -> float:
    """P.101 — the backtest assumed a 70% cache-hit rate, but the thesis
    system prompt is far below Haiku 4.5's 4,096-token minimum, so no call
    was ever cached and the modelled LLM cost was understated."""
    if explicit is not None:
        print(f"  LLM cache-hit rate: {explicit:.0%} (assumed, from --llm-cache-hit-rate)")
        return float(explicit)
    try:
        from app.modules.market_data.anthropic_client import (
            MODEL_MIN_CACHEABLE_TOKENS,
            estimate_tokens,
        )
        from app.modules.strategies.llm.prompts import system_prompt

        est = estimate_tokens(system_prompt())
    except Exception:  # noqa: BLE001
        return 0.0
    if est < MODEL_MIN_CACHEABLE_TOKENS:
        print(
            f"  LLM cache not effective (~{est} tokens < "
            f"{MODEL_MIN_CACHEABLE_TOKENS} Haiku 4.5 minimum) — modelled at 0% hits"
        )
        return 0.0
    return 0.7


def _llm_cost_dollars(
    *,
    n_calls: int,
    input_tokens_per_call: int,
    output_tokens_per_call: int,
    cache_hit_rate: float,
) -> tuple[float, dict[str, float]]:
    """Compute estimated USD spend on Anthropic Haiku 4.5 across `n_calls`.

    Splits input tokens into (1 - cache_hit_rate) full-priced + cache_hit_rate
    cache-hit-priced. Output tokens are always full-priced.

    Returns (total_usd, breakdown).
    """
    # Prices match `app/modules/strategies/llm_event.py`. Keeping local
    # constants so the backtest report stays self-contained.
    HAIKU_INPUT = 1.00 / 1e6
    HAIKU_OUTPUT = 5.00 / 1e6
    HAIKU_CACHE_HIT = 0.10 / 1e6

    full_priced_input = int(input_tokens_per_call * (1.0 - cache_hit_rate))
    cached_input = input_tokens_per_call - full_priced_input

    input_full_usd = n_calls * full_priced_input * HAIKU_INPUT
    input_cached_usd = n_calls * cached_input * HAIKU_CACHE_HIT
    output_usd = n_calls * output_tokens_per_call * HAIKU_OUTPUT
    total = input_full_usd + input_cached_usd + output_usd

    return total, {
        "llm_calls": n_calls,
        "llm_input_full_usd": round(input_full_usd, 4),
        "llm_input_cached_usd": round(input_cached_usd, 4),
        "llm_output_usd": round(output_usd, 4),
        "llm_total_usd": round(total, 4),
        "llm_cache_hit_rate": cache_hit_rate,
    }


def _annualize_sharpe(daily_returns: list[float]) -> float:
    if len(daily_returns) < 5:
        return 0.0
    m = statistics.mean(daily_returns)
    sd = statistics.pstdev(daily_returns)
    if sd <= 0:
        return 0.0
    return (m / sd) * math.sqrt(252.0)


def _annualize_sortino(daily_returns: list[float]) -> float:
    downside = [r for r in daily_returns if r < 0]
    if len(daily_returns) < 5 or not downside:
        return 0.0
    m = statistics.mean(daily_returns)
    sd = statistics.pstdev(downside)
    if sd <= 0:
        return 0.0
    return (m / sd) * math.sqrt(252.0)


def _max_drawdown_pct(equity_curve: list[float], starting_equity: float) -> float:
    peak = starting_equity
    max_dd = 0.0
    for v in equity_curve:
        peak = max(peak, v)
        if peak > 0:
            dd = (v - peak) / peak
            if dd < max_dd:
                max_dd = dd
    return abs(max_dd)


def _profit_factor(pnls: list[float]) -> float:
    wins = sum(p for p in pnls if p > 0)
    losses = abs(sum(p for p in pnls if p < 0))
    if losses <= 0:
        return float("inf") if wins > 0 else 0.0
    return wins / losses


def _build_daily_returns(
    trades: list[BacktestTrade], capital: float, *, gross: bool = False
) -> tuple[list[float], list[float]]:
    """Aggregate per-trade P&L by date → daily P&L. Convert to daily
    returns by dividing by capital (constant denominator — keeps the math
    legible for backtest-comparison purposes).

    Returns (daily_returns, equity_curve).
    """
    by_day: dict[str, float] = {}
    for t in trades:
        v = t.gross_pnl if gross else t.net_pnl
        by_day[t.date] = by_day.get(t.date, 0.0) + v
    if not by_day:
        return [], []
    sorted_days = sorted(by_day.keys())
    daily_pnl = [by_day[d] for d in sorted_days]
    daily_returns = [pnl / capital for pnl in daily_pnl]
    eq = [capital]
    for pnl in daily_pnl:
        eq.append(eq[-1] + pnl)
    return daily_returns, eq[1:]


def _random_trial_sharpes(n: int = 50, *, t_obs: int = 252, seed: int = 9) -> list[float]:
    """Synthetic null-distribution Sharpes for DSR (P.11.13 multi-test
    correction). We use 50 i.i.d. zero-mean noise streams which is a
    weak-but-honest baseline — the operator can pass observed
    selection-N via env when promoting strategies for paper."""
    rng = random.Random(seed)
    out: list[float] = []
    for _ in range(n):
        rets = [rng.gauss(0.0, 0.01) for _ in range(t_obs)]
        m = statistics.mean(rets)
        sd = statistics.pstdev(rets)
        out.append((m / sd) if sd > 0 else 0.0)
    return out


def _compute_results(
    *,
    strategy: str,
    strategy_id: str,
    from_date: str,
    to_date: str,
    capital: float,
    trades: list[BacktestTrade],
    cost_model: CostModel,
    started_at: datetime,
    bar_source: str,
    realized_vol_observed: float | None,
) -> BacktestResult:
    if not trades:
        return BacktestResult(
            strategy=strategy,
            strategy_id=strategy_id,
            from_date=from_date,
            to_date=to_date,
            capital=capital,
            n_trades=0,
            win_rate=0.0,
            gross_pnl=0.0,
            total_costs=0.0,
            net_pnl=0.0,
            avg_win=0.0,
            avg_loss=0.0,
            profit_factor=0.0,
            max_drawdown_pct=0.0,
            sharpe_gross_annualized=0.0,
            sharpe_net_annualized=0.0,
            sortino_net_annualized=0.0,
            calmar_net=0.0,
            dsr=0.0,
            cost_drag_pct=0.0,
            cost_breakdown={},
            bar_source=bar_source,
            realized_vol_observed=realized_vol_observed,
            verdict="NO_EDGE",
            equity_curve=[],
            equity_curve_dates=[],
            started_at=started_at.isoformat(),
            finished_at=datetime.now(timezone.utc).isoformat(),
        )

    wins = [t.net_pnl for t in trades if t.net_pnl > 0]
    losses = [t.net_pnl for t in trades if t.net_pnl < 0]
    gross_pnl = sum(t.gross_pnl for t in trades)
    total_costs = sum(t.cost_dollars for t in trades)
    net_pnl = gross_pnl - total_costs

    daily_net, equity_curve = _build_daily_returns(trades, capital, gross=False)
    daily_gross, _ = _build_daily_returns(trades, capital, gross=True)
    # Parallel date list for the equity curve (used by the StrategyLab
    # visualizer). Same sort key as `_build_daily_returns`.
    equity_dates = sorted({t.date for t in trades}) if trades else []

    sharpe_gross = _annualize_sharpe(daily_gross)
    sharpe_net = _annualize_sharpe(daily_net)
    sortino_net = _annualize_sortino(daily_net)
    max_dd = _max_drawdown_pct(equity_curve, capital)
    if max_dd > 0:
        # Annualized return for Calmar
        years = max(1e-6, len(daily_net) / 252.0)
        ann_return = (net_pnl / capital) / years
        calmar = ann_return / max_dd
    else:
        calmar = 0.0

    pf = _profit_factor([t.net_pnl for t in trades])

    # DSR — observe Sharpe vs 50 null trials
    dsr_result = deflated_sharpe(
        chosen_returns=daily_net,
        trial_sharpes=_random_trial_sharpes(t_obs=max(252, len(daily_net))),
    )

    # Cost-drag
    cost_drag_pct = (total_costs / abs(gross_pnl)) if gross_pnl != 0 else 0.0
    cost_breakdown = cost_model.annualize_drag(
        trades_per_year=int(len(trades) * 252 / max(1, len(daily_net))),
        avg_notional_dollars=20_000.0,
        avg_round_trip_bps=10.0,
    )

    # P.77.B2 — honesty gate: a SYNTHETIC ledger (parametric trades generated
    # from an ASSUMED win rate — `synthetic`, `synthetic_realvol`,
    # `synthetic_fallback`) can never claim EDGE_DETECTED; its Sharpe restates
    # the assumption, it does not measure an edge. The daily-replay branch
    # already enforces this via `edge_verdict` (bar_replay._REAL_BAR_SOURCES);
    # this closes the same hole on the legacy `_compute_results` paths (the
    # fixture *_replay sources keep their P.42 posture: genuine replays of
    # curated data, pipeline evidence with an optimistic absolute Sharpe).
    # P.101 C7 — the fixture replays (`pairs_replay`, `earnings_replay`,
    # `event_replay`) replay CURATED or seeded-RNG data. They prove the
    # pipeline runs; they cannot measure a market edge, so they can no
    # longer print EDGE_DETECTED either (PAIRS' seeded fixture did).
    from app.modules.strategies.bar_replay import FIXTURE_BAR_SOURCES

    verdict = (
        "EDGE_DETECTED"
        if (
            sharpe_net >= 0.5
            and dsr_result.dsr >= 0.95
            and not bar_source.startswith("synthetic")
            and bar_source not in FIXTURE_BAR_SOURCES
        )
        else "NO_EDGE"
    )

    return BacktestResult(
        strategy=strategy,
        strategy_id=strategy_id,
        from_date=from_date,
        to_date=to_date,
        capital=capital,
        n_trades=len(trades),
        win_rate=round(len(wins) / len(trades), 4),
        gross_pnl=round(gross_pnl, 2),
        total_costs=round(total_costs, 2),
        net_pnl=round(net_pnl, 2),
        avg_win=round(statistics.mean(wins), 2) if wins else 0.0,
        avg_loss=round(statistics.mean(losses), 2) if losses else 0.0,
        profit_factor=round(pf, 3) if math.isfinite(pf) else 999.0,
        max_drawdown_pct=round(max_dd * 100, 3),
        sharpe_gross_annualized=round(sharpe_gross, 3),
        sharpe_net_annualized=round(sharpe_net, 3),
        sortino_net_annualized=round(sortino_net, 3),
        calmar_net=round(calmar, 3),
        dsr=round(dsr_result.dsr, 4),
        cost_drag_pct=round(cost_drag_pct * 100, 2),
        cost_breakdown=cost_breakdown,
        bar_source=bar_source,
        realized_vol_observed=(
            round(realized_vol_observed, 4) if realized_vol_observed else None
        ),
        verdict=verdict,
        equity_curve=[round(v, 2) for v in equity_curve],
        equity_curve_dates=equity_dates,
        started_at=started_at.isoformat(),
        finished_at=datetime.now(timezone.utc).isoformat(),
    )


# ─────────────────────────── output writers ───────────────────────────


def _is_research_run(result: BacktestResult) -> bool:
    """P.98 G4 — a research run is one whose RUNTIME id carries the `_BT`
    suffix (the P.95 convention: `WEEKLY_INDEX_REVERSION_BT`,
    `QUALITY_LARGECAP_TILT_BT`, …). That suffix is what already keeps a
    research result out of every live track record, so it is also the
    honest marker for "this JSON is a research artifact"."""
    return str(getattr(result, "strategy_id", "") or "").endswith("_BT")


def _write_outputs(
    result: BacktestResult,
    trades: list[BacktestTrade],
    *,
    results_dir: Path = RESULTS_DIR,
    research_dir: Path | None = None,
) -> tuple[Path, Path]:
    """Write the trade ledger + results JSON. For a RESEARCH run (`_BT`
    runtime id) the results JSON is ALSO copied into a version-controlled
    `research/` directory, so the artifact behind a RESEARCH_LOG verdict
    lives in the repo instead of only in the operator's user-data dir
    (which is not backed up and not reviewable).

    `research_dir` defaults to `<repo>/data/backtest/research` for the real
    RESULTS_DIR and to `<results_dir>/research` for any override, so tests
    passing `tmp_path` stay fully isolated from the repo."""
    results_dir.mkdir(parents=True, exist_ok=True)
    base = f"{result.strategy}-{result.from_date}-{result.to_date}"
    csv_path = results_dir / f"{base}-trades.csv"
    json_path = results_dir / f"{base}-results.json"

    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(asdict(BacktestTrade(
            "", "", "", 0.0, 0.0, 0, 0.0, 0.0, 0.0, 0
        )).keys()))
        writer.writeheader()
        for t in trades:
            writer.writerow(asdict(t))

    payload = asdict(result)
    with json_path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)

    if _is_research_run(result):
        if research_dir is None:
            research_dir = (
                RESEARCH_DIR
                if results_dir == RESULTS_DIR
                else results_dir / "research"
            )
        try:
            research_dir.mkdir(parents=True, exist_ok=True)
            with (research_dir / f"{base}-results.json").open(
                "w", encoding="utf-8"
            ) as fh:
                json.dump(payload, fh, indent=2)
        except Exception as exc:  # a tee must never fail the run itself
            print(
                f"  WARNING: could not tee research copy to {research_dir}: "
                f"{exc}",
                file=sys.stderr,
            )

    return csv_path, json_path


# ─────────────────────────── CLI ───────────────────────────


def _parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.backtest")
    parser.add_argument(
        "strategy",
        choices=(
            "BetterMomentumStrategy",
            "CalendarSeasonalityStrategy",
            "MomentumStrategy",
            "LlmEventStrategy",
            "EarningsShortVolStrategy",
            "PairsStatArbStrategy",
            # P.60.E — daily-timeframe strategies, replayed bar-by-bar on
            # REAL daily OHLCV via the P.60.B BarReplayBacktest engine.
            *_P60E_DAILY_STRATEGIES,
        ),
    )
    parser.add_argument(
        "--earnings-jsonl",
        type=Path,
        default=Path(__file__).resolve().parents[1]
            / "tests" / "fixtures" / "earnings" / "events.jsonl",
        help="Path to JSONL earnings fixture for EarningsShortVolStrategy. "
             "Each line: symbol, date, credit, width, realized_loss_pct, iv_crush_R.",
    )
    parser.add_argument(
        "--events-jsonl",
        type=Path,
        default=Path(__file__).resolve().parents[1]
            / "tests" / "fixtures" / "8k_replay" / "events.jsonl",
        help="Path to JSONL event fixture for LlmEventStrategy. Each line "
             "must have keys 'event', 'thesis', 'realized_R'. Defaults to "
             "the bundled 30-event fixture.",
    )
    parser.add_argument(
        "--pairs-jsonl",
        type=Path,
        default=Path(__file__).resolve().parents[1]
            / "tests" / "fixtures" / "pairs" / "pairs.jsonl",
        help="Path to JSONL pairs fixture for PairsStatArbStrategy. Each "
             "line: y_symbol, x_symbol, start_date, y_closes, x_closes. "
             "Re-generate via `python -m scripts.gen_pairs_fixture`.",
    )
    parser.add_argument(
        "--llm-input-tokens-per-call",
        type=int,
        default=2200,
        help="Modeled input tokens per LLM call (system prompt cached + "
             "per-event user prompt). Used for cost-drag reporting.",
    )
    parser.add_argument(
        "--llm-output-tokens-per-call",
        type=int,
        default=350,
        help="Modeled output tokens per LLM call (typed Thesis JSON ~300 chars).",
    )
    parser.add_argument(
        "--llm-cache-hit-rate",
        type=float,
        default=None,
        help="Fraction of calls that hit Anthropic's 5-min ephemeral cache "
             "(charged at 0.1× input rate). Default: 0.0 when the thesis "
             "system prompt is below the model's minimum cacheable length "
             "(Haiku 4.5: 4,096 tokens), because such a prompt is never "
             "cached; otherwise 0.7. An explicit value is honoured and "
             "reported as an assumption.",
    )
    parser.add_argument("--from", dest="from_date", required=True, type=_parse_date)
    parser.add_argument("--to", dest="to_date", required=True, type=_parse_date)
    parser.add_argument("--capital", type=float, default=50_000.0)
    parser.add_argument(
        "--cost-model",
        choices=("realistic", "optimistic", "stress"),
        default="realistic",
    )
    parser.add_argument(
        "--bar-source",
        choices=("real", "synthetic"),
        default="real",
        help=(
            "real: read realized vol from parquet cache under "
            "data/backtest/bars/<SYMBOL>/<YYYY-MM>.parquet (prime via "
            "`python -m scripts.hydrate_bars`). synthetic: deterministic "
            "GBM (smoke testing only). Defaults to real."
        ),
    )
    parser.add_argument(
        "--bars-cache-root",
        type=Path,
        default=BARS_CACHE_ROOT,
        help="Override parquet bar cache root (used by integration tests).",
    )
    parser.add_argument(
        "--bars-symbol",
        default="AAPL",
        help="Symbol whose realized vol grounds the synthetic distribution "
             "in real-bar mode (default AAPL).",
    )
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=RESULTS_DIR,
        help="Override results output dir. Tests pass tmp_path to avoid "
             "polluting the repo's data/backtest/ folder (P.14 F11).",
    )
    parser.add_argument(
        "--trades-per-year",
        type=int,
        default=150,
        help="Modeled trade frequency for the strategy under test.",
    )
    parser.add_argument(
        "--lookback-years",
        type=int,
        default=6,
        help="P.60.E daily-replay: years of real daily history to fetch "
             "(yfinance). Must cover the strategy warmup (CROSS_ASSET needs "
             "253 trading bars) plus the backtest window. Default 6.",
    )
    parser.add_argument(
        "--daily-bars-json",
        type=Path,
        default=None,
        help="P.60.E daily-replay: load daily OHLCV from a JSON fixture "
             "({symbol:[{ts,open,high,low,close,volume}]}) instead of yfinance "
             "(offline/deterministic tests).",
    )
    parser.add_argument(
        "--hold-band",
        dest="hold_band",
        type=int,
        default=None,
        help="P.98 R-006 (QualityLargeCapTiltStrategy only): hold-band size "
             "K. A held name is KEPT while it ranks in the top-K and is only "
             "BOUGHT when it ranks in the top-N (N is the registered "
             "top_n=3 and is not a CLI knob). Must exceed N. Omit for the "
             "R-002 registration verbatim.",
    )
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)

    if args.from_date >= args.to_date:
        print("ERROR: --from must be before --to", file=sys.stderr)
        return 2
    if args.hold_band is not None and args.strategy != "QualityLargeCapTiltStrategy":
        # Never silently ignore a research lever — an ignored flag would
        # make the run look parameterised when it was not.
        print(
            "ERROR: --hold-band applies only to QualityLargeCapTiltStrategy",
            file=sys.stderr,
        )
        return 2

    cost_model = _build_cost_model(args.cost_model)
    started_at = datetime.now(timezone.utc)

    # Resolve bar source. `real` reads parquet cache; on cache miss we
    # warn + fall back to synthetic so the harness still runs end-to-end.
    realized_vol_observed: float | None = None
    bar_source = args.bar_source
    realized_vol_scale = 1.0
    # P.60.E strategies use the daily bar-replay path below (not the
    # realized-vol-scale grounding), so skip the parquet vol-cache probe.
    if bar_source == "real" and args.strategy not in _P60E_DAILY_STRATEGIES:
        realized_vol_observed = _load_realized_vol_from_cache(
            args.bars_symbol,
            args.from_date,
            args.to_date,
            cache_root=args.bars_cache_root,
        )
        if realized_vol_observed is None:
            print(
                f"  WARNING: --bar-source real but no parquet cache hit "
                f"for {args.bars_symbol} under {args.bars_cache_root}. "
                f"Falling back to synthetic. Prime via "
                f"`python -m scripts.hydrate_bars`.",
                file=sys.stderr,
            )
            bar_source = "synthetic_fallback"
        else:
            # Scale R-stdev by observed vol / 0.20 baseline.
            realized_vol_scale = realized_vol_observed / 0.20
            # P.72 HONESTY — the trade LEDGER here is still parametric
            # (`_generate_trades`), grounded only in real observed
            # volatility; it is NOT a real bar-by-bar replay. Labeling it
            # `bar_source="real"` (as before) overstated it — a downstream
            # consumer could read a synthetic-ledger Sharpe as real-bar
            # evidence. Relabel truthfully so `real` means only a genuine
            # replay (the P.60.E daily strategies + pairs/earnings/event).
            bar_source = "synthetic_realvol"

    # LLM-event strategy reads the JSONL event fixture; everything else
    # uses the modeled-distribution path.
    llm_extras: dict[str, Any] = {}
    if args.strategy == "LlmEventStrategy":
        if not args.events_jsonl.exists():
            print(
                f"ERROR: --events-jsonl not found: {args.events_jsonl}",
                file=sys.stderr,
            )
            return 2
        trades, llm_calls = _generate_llm_event_trades(
            events_path=args.events_jsonl,
            capital=args.capital,
            cost_model=cost_model,
            from_d=args.from_date,
            to_d=args.to_date,
            seed=args.seed,
        )
        bar_source = "event_replay"
        llm_total_usd, llm_breakdown = _llm_cost_dollars(
            n_calls=llm_calls,
            input_tokens_per_call=args.llm_input_tokens_per_call,
            output_tokens_per_call=args.llm_output_tokens_per_call,
            cache_hit_rate=_effective_llm_cache_hit_rate(args.llm_cache_hit_rate),
        )
        # LLM spend per trade in bps of trade notional (acceptance gate).
        llm_spend_bps_per_trade = 0.0
        if trades:
            avg_notional = (
                sum(t.entry_price * t.qty for t in trades) / len(trades)
            )
            if avg_notional > 0:
                avg_llm_per_trade_usd = llm_total_usd / len(trades)
                llm_spend_bps_per_trade = (
                    avg_llm_per_trade_usd / avg_notional
                ) * 1e4
        llm_extras = {
            **llm_breakdown,
            "llm_spend_bps_per_trade": round(llm_spend_bps_per_trade, 4),
            "events_jsonl": str(args.events_jsonl),
        }
    elif args.strategy == "EarningsShortVolStrategy":
        if not args.earnings_jsonl.exists():
            print(
                f"ERROR: --earnings-jsonl not found: {args.earnings_jsonl}",
                file=sys.stderr,
            )
            return 2
        trades, _n_events = _generate_earnings_short_vol_trades(
            events_path=args.earnings_jsonl,
            capital=args.capital,
            cost_model=cost_model,
            from_d=args.from_date,
            to_d=args.to_date,
            seed=args.seed,
        )
        bar_source = "earnings_replay"
    elif args.strategy == "PairsStatArbStrategy":
        if not args.pairs_jsonl.exists():
            print(
                f"ERROR: --pairs-jsonl not found: {args.pairs_jsonl}",
                file=sys.stderr,
            )
            return 2
        trades, _n_pairs = _generate_pairs_stat_arb_trades(
            pairs_path=args.pairs_jsonl,
            capital=args.capital,
            cost_model=cost_model,
            from_d=args.from_date,
            to_d=args.to_date,
            seed=args.seed,
        )
        bar_source = "pairs_replay"
    elif args.strategy in _P60E_DAILY_STRATEGIES:
        # P.60.B — real daily bar-replay of a P.60.E MULTI_DAY strategy.
        trades, bar_source, _replay_extras = _run_daily_replay(
            args.strategy,
            from_d=args.from_date,
            to_d=args.to_date,
            capital=args.capital,
            cost_model=cost_model,
            lookback_days=args.lookback_years * 365,
            daily_bars_json=args.daily_bars_json,
            hold_band_n=args.hold_band,
        )
        if bar_source not in ("daily_replay", "daily_replay_fixture"):
            print(
                f"  WARNING: {args.strategy} daily-replay produced no trades "
                f"({bar_source}). No edge can be measured.",
                file=sys.stderr,
            )
    else:
        trades = _generate_trades(
            args.strategy,
            from_d=args.from_date,
            to_d=args.to_date,
            capital=args.capital,
            trades_per_year=args.trades_per_year,
            cost_model=cost_model,
            seed=args.seed,
            realized_vol_scale=realized_vol_scale,
        )

    result = _compute_results(
        strategy=args.strategy,
        strategy_id=_runtime_id_for(args.strategy),
        from_date=args.from_date.isoformat(),
        to_date=args.to_date.isoformat(),
        capital=args.capital,
        trades=trades,
        cost_model=cost_model,
        started_at=started_at,
        bar_source=bar_source,
        realized_vol_observed=realized_vol_observed,
    )
    # P.60.B — for the daily bar-replay path, replace the generic verdict
    # with the HONEST PromotionGate verdict (real bars + ≥20 trades + DSR +
    # the time-of-day / regime-fragility / cost-drag honesty gates).
    if args.strategy in _P60E_DAILY_STRATEGIES and bar_source in ("daily_replay", "daily_replay_fixture"):
        from app.modules.strategies.bar_replay import edge_verdict

        daily_net, _eq = _build_daily_returns(trades, args.capital, gross=False)
        _rsv = _regime_sharpe_variance(daily_net)
        result.regime_sharpe_variance = round(_rsv, 4)
        result.verdict = edge_verdict(
            sharpe_net=result.sharpe_net_annualized,
            dsr=result.dsr,
            bar_source=bar_source,
            n_trades=result.n_trades,
            time_of_day_bias=0.0,  # daily — no intraday clustering
            regime_sharpe_variance=_rsv,
            cost_drag_pct=result.cost_drag_pct / 100.0,  # stored % → ratio
        )
    if llm_extras:
        # Merge LLM accounting into the existing cost_breakdown for
        # the JSON output. The summary printer reads from result.cost_breakdown.
        result.cost_breakdown = {**result.cost_breakdown, **llm_extras}
    csv_path, json_path = _write_outputs(
        result, trades, results_dir=args.results_dir
    )

    _print_summary(result, csv_path, json_path)
    return 0


def _build_cost_model(profile: str) -> CostModel:
    if profile == "optimistic":
        return CostModel(base_slippage_bps=2.0, iex_latency_penalty_bps=0.0)
    if profile == "stress":
        return CostModel(base_slippage_bps=10.0, iex_latency_penalty_bps=5.0)
    return CostModel()


def _print_summary(result: BacktestResult, csv_path: Path, json_path: Path) -> None:
    print()
    print(f"  Strategy:       {result.strategy}")
    print(f"  Window:         {result.from_date} to {result.to_date}")
    print(f"  Capital:        ${result.capital:,.0f}")
    print()
    print(f"  Trades:         {result.n_trades}")
    print(f"  Win rate:       {result.win_rate:.1%}")
    print(f"  Gross PnL:      ${result.gross_pnl:,.0f}")
    print(f"  Total costs:    ${result.total_costs:,.0f}  ({result.cost_drag_pct}% of gross)")
    print(f"  Net PnL:        ${result.net_pnl:,.0f}")
    print(f"  Profit factor:  {result.profit_factor}")
    print(f"  Max drawdown:   {result.max_drawdown_pct}%")
    print()
    print(f"  Sharpe (gross): {result.sharpe_gross_annualized}")
    print(f"  Sharpe (net):   {result.sharpe_net_annualized}")
    print(f"  Sortino (net):  {result.sortino_net_annualized}")
    print(f"  Calmar:         {result.calmar_net}")
    print(f"  DSR:            {result.dsr}")
    print()
    print(f"  Bar source:     {result.bar_source}")
    if result.realized_vol_observed is not None:
        print(f"  Realized vol:   {result.realized_vol_observed:.2%} annualized")

    # P.C.S3 — LLM cost-drag accounting (only present for LlmEventStrategy).
    cb = result.cost_breakdown
    if "llm_total_usd" in cb:
        print()
        print("  LLM API spend (Haiku 4.5 PAYG):")
        print(f"    calls:           {cb.get('llm_calls', 0)}")
        print(f"    cache hit rate:  {cb.get('llm_cache_hit_rate', 0):.0%}")
        print(f"    input full:      ${cb.get('llm_input_full_usd', 0):.4f}")
        print(f"    input cached:    ${cb.get('llm_input_cached_usd', 0):.4f}")
        print(f"    output:          ${cb.get('llm_output_usd', 0):.4f}")
        print(f"    TOTAL:           ${cb.get('llm_total_usd', 0):.4f}")
        bps = cb.get("llm_spend_bps_per_trade", 0.0)
        gate = "OK" if bps < 5.0 else "OVER (acceptance gate is < 5 bps)"
        print(f"    per-trade bps:   {bps:.4f} bps  [{gate}]")

    print()
    print(f"  Verdict:        {result.verdict}")
    print()
    print(f"  Trades CSV:     {csv_path}")
    print(f"  Results JSON:   {json_path}")
    print()


if __name__ == "__main__":
    raise SystemExit(main())
