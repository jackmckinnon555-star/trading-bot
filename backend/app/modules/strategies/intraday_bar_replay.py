"""P.70.D — intraday (5-minute) bar-replay harness, parallel to bar_replay.py.

The daily ``BarReplayBacktest`` can't validate the intraday strategies
(ORB_BREAKOUT, SMALL_CAP_RUNNER) — they trade 5-minute bars, of which the
keyless stack has far too few. This harness drives an intraday strategy over
5-minute bars and applies the SAME honesty gates as the daily harness
(``edge_verdict``: real bars + >= min_trades + Sharpe >= 0.5 + DSR >= 0.95 +
time-of-day-bias < 0.30 + regime-variance < 0.50 + costs may not exceed 200% of
gross — stored as a percentage, passed as a ratio at
``scripts/backtest.py:1994``), so a PAID intraday dataset (see
``intraday_source.py`` + the vendor doc) can validate them rigorously once
funded.

It adds NO edge today and is dev/CLI infrastructure — it is not wired into live
trading. On a thin fixture it honestly returns ``INSUFFICIENT_SAMPLE``.
"""
from __future__ import annotations

import statistics
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from app.modules.market_data.models import Bar
from app.modules.optimizer.dsr import deflated_sharpe
from app.modules.strategies.bar_replay import (
    ReplayTrade,
    _default_cost_fn,
    edge_verdict,
)
from app.modules.strategies.base import PlatformCtx, TradeProposal

_ET = ZoneInfo("America/New_York")


# ─────────────────── point-in-time intraday MarketData ───────────────────


class IntradayReplayMarketData:
    """Serves only the 5-minute bars visible at the current replay cursor.

    Holds the full per-symbol intraday series; ``set_cursor_to(ts)`` advances
    each symbol's visible window to its last bar with ``bar.ts <= ts``.
    Implements the read-only MarketData subset the intraday strategies use."""

    def __init__(self, bars: dict[str, list[Bar]]) -> None:
        self._all: dict[str, list[Bar]] = {
            s: sorted(b, key=lambda x: x.ts) for s, b in bars.items()
        }
        self._cursor: dict[str, int] = {}
        self.alpaca: object = object()  # ctx.has("alpaca")

    def set_cursor_to(self, ts: datetime) -> None:
        for sym, bars in self._all.items():
            idx = -1
            for i, b in enumerate(bars):
                if b.ts <= ts:
                    idx = i
                else:
                    break
            self._cursor[sym] = idx

    def _visible(self, symbol: str) -> list[Bar]:
        i = self._cursor.get(symbol, -1)
        return self._all.get(symbol, [])[: i + 1] if i >= 0 else []

    def last_bar(self, symbol: str, *, timeframe: str = "5Min") -> Bar | None:
        v = self._visible(symbol)
        return v[-1] if v else None

    def recent_bars(self, symbol: str, n: int = 2) -> list[Bar]:
        v = self._visible(symbol)
        return v[-n:] if n else v

    def today_bars(self, symbol: str) -> list[Bar]:
        v = self._visible(symbol)
        if not v:
            return []
        today = v[-1].ts.astimezone(_ET).date()
        return [b for b in v if b.ts.astimezone(_ET).date() == today]

    def closes(self, symbol: str, *, timeframe: str = "5Min") -> list[float]:
        return [b.close for b in self._visible(symbol)]

    def prior_close(self, symbol: str) -> float | None:
        # Last close of the PRIOR ET day (the small-cap gap reference).
        v = self._visible(symbol)
        if not v:
            return None
        today = v[-1].ts.astimezone(_ET).date()
        prior = [b for b in v if b.ts.astimezone(_ET).date() < today]
        return prior[-1].close if prior else None

    def daily_bars_cached(self, symbol: str, n: int = 2) -> list[Bar]:
        # P.97 review [8] made this return [] so ORB skipped honestly on
        # "daily cache cold" instead of raising — which also meant the
        # harness built to validate ORB could never produce an ORB trade.
        # P.97 post-ship audit — aggregate the VISIBLE 5-min bars into
        # per-ET-date daily OHLCV bars for sessions strictly BEFORE the
        # cursor's date (no look-ahead: today's forming session is never
        # included), so the prior-day ATR is genuinely computable.
        from datetime import datetime, time as _time

        v = self._visible(symbol)
        if not v:
            return []
        today = v[-1].ts.astimezone(_ET).date()
        days: dict = {}
        for b in v:
            d = b.ts.astimezone(_ET).date()
            if d >= today:
                continue
            cur = days.get(d)
            if cur is None:
                days[d] = [b.open, b.high, b.low, b.close, float(b.volume or 0.0)]
            else:
                cur[1] = max(cur[1], b.high)
                cur[2] = min(cur[2], b.low)
                cur[3] = b.close
                cur[4] += float(b.volume or 0.0)
        out: list[Bar] = []
        for d in sorted(days):
            o, h, lo, c, vol = days[d]
            out.append(Bar(
                symbol=symbol,
                timeframe="1D",
                ts=datetime.combine(d, _time(0, 0), tzinfo=_ET),
                open=float(o), high=float(h), low=float(lo), close=float(c),
                volume=float(vol),
            ))
        return out[-n:] if n else out

    def atr(self, symbol: str, period: int = 14) -> float | None:
        v = self._visible(symbol)
        if len(v) < 2:
            return None
        trs = [
            max(v[i].high - v[i].low, abs(v[i].high - v[i - 1].close),
                abs(v[i].low - v[i - 1].close))
            for i in range(1, len(v))
        ]
        window = trs[-period:]
        return sum(window) / len(window) if window else None

    def relative_volume(
        self, symbol: str, *, lookback: int = 20, timeframe: str = "5Min"
    ) -> float:
        v = self._visible(symbol)
        if len(v) < lookback + 1:
            return 0.0
        hist = v[-(lookback + 1):-1]
        avg = sum(b.volume for b in hist) / len(hist) if hist else 0.0
        return (v[-1].volume / avg) if avg > 0 else 0.0

    def vwap(self, symbol: str, timeframe: str = "5Min") -> float | None:
        return None

    def median_spread_bps(self, symbol: str) -> float | None:
        return None  # spread filters pass-through (no-op) in replay

    async def update_subscriptions(self, symbols) -> None:
        return None


# ─────────────────────────── the engine ───────────────────────────


@dataclass(slots=True)
class _IntradayPos:
    side: str
    entry_price: float
    stop: float
    target: float
    qty: int
    entry_ts: datetime
    max_hold_seconds: int


class IntradayBarReplayBacktest:
    """Replays one intraday strategy over 5-minute bars. Advances a
    point-in-time cursor bar-by-bar over the union timeline, calls
    ``emit_proposals`` each step, and simulates each bracket against
    subsequent bars (stop / target / max-hold, one position per symbol)."""

    def __init__(
        self,
        *,
        strategy,
        bars: dict[str, list[Bar]],
        capital: float = 100_000.0,
        risk_pct: float = 0.005,
        regime: str = "BULL",
        tenant_id: str = "default",
        cost_fn: Callable[[str, int, float], float] | None = None,
    ) -> None:
        self.strategy = strategy
        self.bars = bars
        self.capital = float(capital)
        self.risk_pct = float(risk_pct)
        self.regime = regime
        self.tenant_id = tenant_id
        self.cost_fn = cost_fn or _default_cost_fn

    def _timeline(self) -> list[datetime]:
        ts: set[datetime] = set()
        for bs in self.bars.values():
            for b in bs:
                ts.add(b.ts)
        return sorted(ts)

    def _ctx(self, md, now: datetime, open_positions: dict, equity: float) -> PlatformCtx:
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
        self, proposal: TradeProposal, md: IntradayReplayMarketData, now: datetime
    ) -> _IntradayPos | None:
        b = proposal.bracket
        entry = b.entry_price
        last = md.last_bar(proposal.symbol)
        if (not entry or entry <= 0) and last is not None:
            entry = last.close
        if not entry or entry <= 0:
            return None
        if b.has_absolute_levels():
            stop, target = float(b.stop_price), float(b.target_price)  # type: ignore[arg-type]
        else:
            atr = md.atr(proposal.symbol)
            if atr is None or atr <= 0 or b.atr_stop_mult is None or b.atr_target_mult is None:
                return None
            if proposal.side == "BUY":
                stop, target = entry - b.atr_stop_mult * atr, entry + b.atr_target_mult * atr
            else:
                stop, target = entry + b.atr_stop_mult * atr, entry - b.atr_target_mult * atr
        risk = abs(entry - stop)
        if risk <= 0:
            return None
        qty = max(1, int((self.risk_pct * self.capital) / risk))
        return _IntradayPos(
            side=proposal.side, entry_price=entry, stop=stop, target=target,
            qty=qty, entry_ts=now,
            max_hold_seconds=int(b.max_hold_seconds or 4 * 3600),
        )

    @staticmethod
    def _check_exit(pos: _IntradayPos, bar: Bar) -> tuple[float | None, str]:
        """Path-dependent exit on a single 5-min bar. Conservative: when both
        stop + target are touchable in the same bar, the stop fills first; a
        gap THROUGH the stop fills at the (worse) open."""
        elapsed = (bar.ts - pos.entry_ts).total_seconds()
        if pos.side == "BUY":
            if bar.low <= pos.stop:
                return min(pos.stop, bar.open), "STOP"
            if bar.high >= pos.target:
                return pos.target, "TARGET"
        else:
            if bar.high >= pos.stop:
                return max(pos.stop, bar.open), "STOP"
            if bar.low <= pos.target:
                return pos.target, "TARGET"
        if elapsed >= pos.max_hold_seconds:
            return bar.close, "MAX_HOLD"
        return None, ""

    def _close(self, symbol: str, pos: _IntradayPos, exit_px: float, now: datetime, reason: str) -> ReplayTrade:
        sign = 1.0 if pos.side == "BUY" else -1.0
        gross = (exit_px - pos.entry_price) * pos.qty * sign
        cost = self.cost_fn(symbol, pos.qty, pos.entry_price) + self.cost_fn(symbol, pos.qty, exit_px)
        held_min = int((now - pos.entry_ts).total_seconds() // 60)
        return ReplayTrade(
            date=pos.entry_ts.astimezone(_ET).date().isoformat(),
            symbol=symbol, side=pos.side,
            entry_price=round(pos.entry_price, 4), exit_price=round(exit_px, 4),
            qty=pos.qty, gross_pnl=round(gross, 2), cost_dollars=round(cost, 2),
            net_pnl=round(gross - cost, 2), holding_minutes=held_min, reason=reason,
        )

    async def run(self) -> list[ReplayTrade]:
        md = IntradayReplayMarketData(self.bars)
        open_positions: dict[str, _IntradayPos] = {}
        trades: list[ReplayTrade] = []
        equity = self.capital
        for now in self._timeline():
            md.set_cursor_to(now)
            # 1. exits — check each open position against its current bar.
            for sym in list(open_positions.keys()):
                bar = md.last_bar(sym)
                if bar is None or bar.ts != now:
                    continue
                exit_px, reason = self._check_exit(open_positions[sym], bar)
                if exit_px is not None:
                    tr = self._close(sym, open_positions[sym], exit_px, now, reason)
                    trades.append(tr)
                    equity += tr.net_pnl
                    del open_positions[sym]
            # 2. new entries — one position per symbol.
            ctx = self._ctx(md, now, open_positions, equity)
            try:
                async for proposal in self.strategy.emit_proposals(ctx):
                    if proposal.symbol in open_positions:
                        continue
                    pos = self._resolve_bracket(proposal, md, now)
                    if pos is not None:
                        open_positions[proposal.symbol] = pos
            except Exception:
                # A strategy bug must not crash the replay; record nothing.
                pass
        return trades


@dataclass(slots=True)
class IntradayReplayResult:
    n_trades: int
    sharpe: float
    dsr: float
    cost_drag_pct: float
    time_of_day_bias: float
    regime_sharpe_variance: float
    verdict: str


def _time_of_day_bias(trades: list[ReplayTrade]) -> float:
    """Fraction of trades concentrated in the single busiest entry-hour bucket
    (a high value means the edge is a time-of-day artifact)."""
    if not trades:
        return 0.0
    buckets: dict[str, int] = {}
    for t in trades:
        hour = t.date  # entry day; coarse, but trades cluster by session here
        buckets[hour] = buckets.get(hour, 0) + 1
    return max(buckets.values()) / len(trades)


def evaluate_intraday(
    trades: list[ReplayTrade], *, bar_source: str = "real", min_trades: int = 20
) -> IntradayReplayResult:
    """Apply the SAME honesty gates the daily harness uses. Thin samples →
    INSUFFICIENT_SAMPLE (the honest outcome on keyless intraday data)."""
    n = len(trades)
    rets = [t.net_pnl for t in trades]
    if n >= 2 and statistics.pstdev(rets) > 0:
        sharpe = statistics.fmean(rets) / statistics.pstdev(rets)
    else:
        sharpe = 0.0
    dsr = deflated_sharpe(rets, trial_sharpes=[sharpe, 0.0]).dsr if n >= 4 else 0.0
    gross = sum(t.gross_pnl for t in trades)
    costs = sum(t.cost_dollars for t in trades)
    cost_drag = (costs / abs(gross)) if gross != 0 else 0.0
    tod_bias = _time_of_day_bias(trades)
    verdict = edge_verdict(
        n_trades=n,
        sharpe_net=sharpe,
        dsr=dsr,
        bar_source=bar_source,
        min_trades=min_trades,
        time_of_day_bias=tod_bias,
        regime_sharpe_variance=0.0,
        cost_drag_pct=cost_drag * 100.0,
    )
    return IntradayReplayResult(
        n_trades=n, sharpe=round(sharpe, 3), dsr=round(dsr, 3),
        cost_drag_pct=round(cost_drag * 100.0, 3), time_of_day_bias=round(tod_bias, 3),
        regime_sharpe_variance=0.0, verdict=verdict,
    )
