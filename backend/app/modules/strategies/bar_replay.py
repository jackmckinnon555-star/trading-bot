"""P.60.B — generic bar-by-bar backtest replay engine (the keystone).

Before this, `scripts/backtest.py` produced an honest `backtest_sharpe`
ONLY for strategies with a bespoke generator (the genuine Kalman pairs
replay); everything else was a parametric trade generator, and
`backtest_validator.py` returned ``NEEDS_BAR_REPLAY`` for every
path-dependent param. PromotionGate's ``backtest_sharpe ≥ 0.5`` gate was
therefore meaningless for most strategies.

`BarReplayBacktest` drives ANY strategy's ``emit_proposals(ctx)`` bar by
bar over cached **daily** OHLCV bars, then simulates each bracket fill
path-dependently (stop / target / max-hold) with a per-name cost model.
The output is a list of ``ReplayTrade`` the CLI feeds into the existing
``_compute_results`` (Sharpe / DSR / EDGE_DETECTED).

**Scope (honest by construction):** DAILY bars only. Keyless intraday
history maxes at ~58 days (yfinance) / ~9 days (rings) — too thin to
backtest credibly — so intraday-timeframe strategies must be flagged
``INSUFFICIENT_HISTORY`` by the caller, NOT replayed here. The P.60.E
roster is deliberately all daily-timeframe so it can clear this honestly.

`ReplayMarketData` is a point-in-time MarketData stub: at replay day *i*
it exposes only bars up to and including day *i*, so a strategy cannot
peek at the future (no look-ahead bias).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from app.modules.market_data.models import Bar
from app.modules.strategies.base import PlatformCtx, TradeProposal


# ─────────────────────────── honesty gates ───────────────────────────
#
# A bar-replay Sharpe only EARNS the PromotionGate's `backtest_sharpe ≥
# 0.5` if it survives the honesty gates: it must come from REAL bars (not
# synthetic), have enough trades, clear DSR, and not be an artifact of
# time-of-day overfit / regime fragility / cost drag.

# Verdicts the harness can return.
EDGE_DETECTED = "EDGE_DETECTED"
NO_EDGE = "NO_EDGE"
INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"
INSUFFICIENT_SAMPLE = "INSUFFICIENT_SAMPLE"

# bar_source values that represent genuine path-aware replays of MARKET data.
_REAL_BAR_SOURCES = frozenset({"real", "daily_replay"})

# P.101 C7 — replays of curated or seeded-RNG fixtures. They run the real
# strategy code, so they are pipeline evidence, but the data is constructed:
# a fixture pair reverts because it was built to. Single source for both the
# verdict here and TrackRecordWriter's `backtest_sharpe` exclusion
# (`pairs_replay` used to count as real here while the writer excluded it).
FIXTURE_BAR_SOURCES = frozenset({"pairs_replay", "earnings_replay", "event_replay", "daily_replay_fixture"})


def needs_intraday_history(timeframe: str) -> bool:
    """True when a strategy's timeframe requires intraday bars to backtest.

    Keyless 5-min history maxes at ~58 days (yfinance) / ~9 days (rings) —
    far too thin to produce a credible Sharpe across regimes. The daily
    bar-replay engine CANNOT honestly backtest such a strategy, so the
    caller must return ``INSUFFICIENT_HISTORY`` rather than fake it. Only
    MULTI_DAY / EVENT_DRIVEN strategies (daily bars, 10+ yr available) are
    backtestable here. The P.60.E roster is all MULTI_DAY by design.
    """
    return (timeframe or "").upper() == "INTRADAY"


def edge_verdict(
    *,
    sharpe_net: float,
    dsr: float,
    bar_source: str,
    n_trades: int,
    time_of_day_bias: float = 0.0,
    regime_sharpe_variance: float = 0.0,
    cost_drag_pct: float = 0.0,
    min_trades: int = 20,
) -> str:
    """The honest PromotionGate verdict. EDGE_DETECTED requires ALL of:
    real bars, ≥ min_trades, Sharpe_net ≥ 0.5, DSR ≥ 0.95, and passing the
    three overfit/fragility honesty gates."""
    if bar_source not in _REAL_BAR_SOURCES:
        return NO_EDGE  # synthetic / parametric can never earn an edge
    if n_trades < min_trades:
        return INSUFFICIENT_SAMPLE
    if not (sharpe_net >= 0.5 and dsr >= 0.95):
        return NO_EDGE
    # honesty gates — a high Sharpe that's an artifact is not an edge.
    if (
        time_of_day_bias >= 0.30
        or regime_sharpe_variance >= 0.50
        or cost_drag_pct >= 2.0
    ):
        return NO_EDGE
    return EDGE_DETECTED


# ─────────────────────────── trade record ───────────────────────────


@dataclass(slots=True)
class ReplayTrade:
    """One simulated round-trip. Field names mirror scripts.backtest's
    ``BacktestTrade`` so the CLI maps them 1:1 into ``_compute_results``."""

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
    reason: str = ""


# ─────────────────────────── point-in-time MarketData stub ───────────────────────────


class ReplayMarketData:
    """Serves only the daily bars visible at the current replay cursor.

    Holds the full per-symbol daily series; ``set_cursor_by_date(d)``
    advances each symbol's visible window to the last bar with
    ``ts.date() <= d``. Implements the read-only subset of the MarketData
    facade that daily-timeframe strategies use (``daily_bars_cached``,
    ``closes``, ``prior_close``, ``last_bar``, ``recent_bars``,
    ``today_bars``, ``atr``, ``relative_volume``). Spread/VWAP getters
    return ``None`` (the matching strategy filters treat ``None`` as a
    no-op pass — correct for a daily backtest)."""

    def __init__(self, daily_bars: dict[str, list[Bar]]) -> None:
        # full chronological series per symbol
        self._all: dict[str, list[Bar]] = {
            s: sorted(bars, key=lambda b: b.ts) for s, bars in daily_bars.items()
        }
        self._cursor: dict[str, int] = {}  # symbol → inclusive index, -1 = none yet
        # ctx.has("alpaca") checks `market_data.alpaca is not None`.
        self.alpaca: object = object()

    def set_cursor_by_date(self, d: date) -> None:
        for sym, bars in self._all.items():
            idx = -1
            for i, b in enumerate(bars):
                if b.ts.date() <= d:
                    idx = i
                else:
                    break
            self._cursor[sym] = idx

    def _visible(self, symbol: str) -> list[Bar]:
        i = self._cursor.get(symbol, -1)
        if i < 0:
            return []
        return self._all.get(symbol, [])[: i + 1]

    # ── facade subset ──
    def daily_bars_cached(self, symbol: str, n: int = 2) -> list[Bar]:
        v = self._visible(symbol)
        return v[-n:] if n else v

    def closes(self, symbol: str, *, timeframe: str = "5Min") -> list[float]:
        return [b.close for b in self._visible(symbol)]

    def prior_close(self, symbol: str) -> float | None:
        v = self._visible(symbol)
        return v[-2].close if len(v) >= 2 else None

    def last_bar(self, symbol: str, *, timeframe: str = "5Min") -> Bar | None:
        v = self._visible(symbol)
        return v[-1] if v else None

    def recent_bars(self, symbol: str, n: int = 2) -> list[Bar]:
        v = self._visible(symbol)
        return v[-n:] if n else v

    def today_bars(self, symbol: str) -> list[Bar]:
        v = self._visible(symbol)
        return [v[-1]] if v else []

    def atr(self, symbol: str, period: int = 14) -> float | None:
        v = self._visible(symbol)
        if len(v) < 2:
            return None
        trs: list[float] = []
        for i in range(1, len(v)):
            h, lo, pc = v[i].high, v[i].low, v[i - 1].close
            trs.append(max(h - lo, abs(h - pc), abs(lo - pc)))
        window = trs[-period:]
        return sum(window) / len(window) if window else None

    def relative_volume(
        self, symbol: str, *, lookback: int = 20, timeframe: str = "5Min"
    ) -> float:
        v = self._visible(symbol)
        if len(v) < lookback + 1:
            return 0.0
        hist = v[-(lookback + 1) : -1]
        avg = sum(b.volume for b in hist) / len(hist) if hist else 0.0
        return (v[-1].volume / avg) if avg > 0 else 0.0

    def vwap(self, symbol: str, timeframe: str = "5Min") -> float | None:
        return None  # daily backtest — VWAP-anchored intraday strats are out of scope

    def median_spread_bps(self, symbol: str) -> float | None:
        return None  # spread filters pass-through (no-op) in a daily backtest

    async def update_subscriptions(self, symbols) -> None:
        return None


# ─────────────────────────── the engine ───────────────────────────


def _default_cost_fn(symbol: str, qty: int, price: float) -> float:
    """Per-leg cost in dollars. ~5 bps/leg (≈10 bps round-trip) — a
    conservative liquid-name default; the CLI can inject a per-name
    CostModel-backed callable instead."""
    return abs(qty) * price * 0.0005


@dataclass(slots=True)
class _OpenPos:
    side: str
    entry_price: float
    stop: float
    target: float
    qty: int
    entry_date: date
    max_hold_days: int
    days_held: int = 0


class BarReplayBacktest:
    """Replays one strategy over cached daily bars.

    ``daily_bars`` maps symbol → chronological list[Bar] (one per trading
    day). The engine advances a point-in-time cursor day by day, calls
    ``emit_proposals``, and simulates each bracket on subsequent days'
    OHLC (stop / target / max-hold), one position per symbol.
    """

    def __init__(
        self,
        *,
        strategy,
        daily_bars: dict[str, list[Bar]],
        capital: float = 100_000.0,
        risk_pct: float = 0.005,
        regime: str = "BULL",
        tenant_id: str = "default",
        cost_fn: Callable[[str, int, float], float] | None = None,
    ) -> None:
        self.strategy = strategy
        self.daily_bars = daily_bars
        self.capital = float(capital)
        self.risk_pct = float(risk_pct)
        self.regime = regime
        self.tenant_id = tenant_id
        self.cost_fn = cost_fn or _default_cost_fn

    def _all_dates(self) -> list[date]:
        ds: set[date] = set()
        for bars in self.daily_bars.values():
            for b in bars:
                ds.add(b.ts.date())
        return sorted(ds)

    def _build_ctx(
        self, md: ReplayMarketData, d: date, open_positions: dict, equity: float
    ) -> PlatformCtx:
        from datetime import datetime, time, timezone

        now = datetime.combine(d, time(15, 55), tzinfo=timezone.utc)
        return PlatformCtx(
            tenant_id=self.tenant_id,
            now=now,
            equity=equity,
            open_positions={s: object() for s in open_positions},
            regime=self.regime,
            market_data=md,
            anthropic=None,
            finnhub=None,
        )

    def _resolve_bracket(
        self, proposal: TradeProposal, md: ReplayMarketData
    ) -> _OpenPos | None:
        b = proposal.bracket
        entry = b.entry_price
        last = md.last_bar(proposal.symbol)
        if (not entry or entry <= 0) and last is not None:
            entry = last.close
        if not entry or entry <= 0:
            return None
        side = proposal.side
        if b.has_absolute_levels():
            stop, target = float(b.stop_price), float(b.target_price)  # type: ignore[arg-type]
        else:
            atr = md.atr(proposal.symbol)
            if atr is None or atr <= 0 or b.atr_stop_mult is None or b.atr_target_mult is None:
                return None
            if side == "BUY":
                stop = entry - b.atr_stop_mult * atr
                target = entry + b.atr_target_mult * atr
            else:
                stop = entry + b.atr_stop_mult * atr
                target = entry - b.atr_target_mult * atr
        per_share_risk = abs(entry - stop)
        if per_share_risk <= 0:
            return None
        qty = max(1, int((self.risk_pct * self.capital) / per_share_risk))
        max_hold_days = max(1, int(b.max_hold_seconds / 86400) or 1)
        return _OpenPos(
            side=side, entry_price=entry, stop=stop, target=target, qty=qty,
            entry_date=md.last_bar(proposal.symbol).ts.date(),  # type: ignore[union-attr]
            max_hold_days=max_hold_days,
        )

    @staticmethod
    def _check_exit(pos: _OpenPos, bar: Bar) -> tuple[float | None, str]:
        """Path-dependent exit on a single day's OHLC. Conservative: when
        both stop and target are touchable in the same day, assume the
        stop fills first (worst case)."""
        if pos.side == "BUY":
            if bar.low <= pos.stop:
                # Gap-through honesty: if the bar OPENED below the stop, the
                # realistic protective fill is the OPEN (worse), not the
                # stop price — otherwise a gappy strategy's backtest P&L is
                # inflated and it could clear PromotionGate it shouldn't.
                return min(pos.stop, bar.open), "STOP"
            if bar.high >= pos.target:
                return pos.target, "TARGET"  # limit leg: stay conservative
        else:  # SELL/short
            if bar.high >= pos.stop:
                return max(pos.stop, bar.open), "STOP"
            if bar.low <= pos.target:
                return pos.target, "TARGET"
        if pos.days_held >= pos.max_hold_days:
            return bar.close, "MAX_HOLD"
        return None, ""

    def _close(
        self, symbol: str, pos: _OpenPos, exit_price: float, d: date, reason: str
    ) -> ReplayTrade:
        sign = 1.0 if pos.side == "BUY" else -1.0
        gross = (exit_price - pos.entry_price) * pos.qty * sign
        cost = self.cost_fn(symbol, pos.qty, pos.entry_price) + self.cost_fn(
            symbol, pos.qty, exit_price
        )
        return ReplayTrade(
            date=d.isoformat(),
            symbol=symbol,
            side=pos.side,
            entry_price=round(pos.entry_price, 4),
            exit_price=round(exit_price, 4),
            qty=pos.qty,
            gross_pnl=round(gross, 2),
            cost_dollars=round(cost, 2),
            net_pnl=round(gross - cost, 2),
            holding_minutes=pos.days_held * 390,  # ~6.5h RTH per held day
            reason=reason,
        )

    async def run(self) -> list[ReplayTrade]:
        md = ReplayMarketData(self.daily_bars)
        dates = self._all_dates()
        open_positions: dict[str, _OpenPos] = {}
        trades: list[ReplayTrade] = []
        equity = self.capital

        for d in dates:
            md.set_cursor_by_date(d)
            # 1. exits first — check each open position against today's bar.
            for sym in list(open_positions.keys()):
                pos = open_positions[sym]
                bar = md.last_bar(sym)
                if bar is None or bar.ts.date() != d:
                    continue  # no fresh bar for this symbol today
                pos.days_held += 1
                exit_price, reason = self._check_exit(pos, bar)
                if exit_price is not None:
                    tr = self._close(sym, pos, exit_price, d, reason)
                    trades.append(tr)
                    equity += tr.net_pnl
                    del open_positions[sym]

            # 2. new entries — one position per symbol across the book.
            ctx = self._build_ctx(md, d, open_positions, equity)
            try:
                async for proposal in self.strategy.emit_proposals(ctx):
                    if proposal.symbol in open_positions:
                        continue
                    pos = self._resolve_bracket(proposal, md)
                    if pos is not None and pos.entry_date == d:
                        open_positions[proposal.symbol] = pos
            except Exception:
                # a strategy bug must not abort the whole replay
                continue

        # 3. force-close anything still open at its last visible bar
        # (stamp the trade with THAT bar's actual date, not the global last).
        for sym, pos in open_positions.items():
            bar = md.last_bar(sym)
            if bar is not None:
                trades.append(
                    self._close(sym, pos, bar.close, bar.ts.date(), "EOD_FORCE")
                )
        return trades
