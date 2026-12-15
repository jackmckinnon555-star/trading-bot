"""FIFTY_TWO_WEEK_HIGH_XS — the literature-faithful CROSS-SECTIONAL
monthly form of George & Hwang (2004). P.82.C — BACKTEST-ONLY.

The roster's live FIFTY_TWO_WEEK_HIGH is a daily per-symbol entry with an
absolute proximity floor (0.97) and a trend filter — a deliberate
adaptation so it can reach the conviction sample floor. George & Hwang's
actual published effect is different in structure:

  * CROSS-SECTIONAL — rank the universe by proximity = close / 52-week
    high and buy the TOP 30% ("winners"), no absolute floor, no trend
    filter; what matters is a name's rank versus peers, not a threshold.
  * MONTHLY — form the portfolio once a month.
  * ~6-MONTH HOLDS — winners are held for six months (overlapping
    portfolios). Approximated here with a 126-trading-day time exit plus
    a wide 20% catastrophe stop (GH use no stops; the platform requires
    a bracket, so the stop is set far enough that the time exit
    dominates) and a far 50% target.

PRE-REGISTERED SPEC (fixed before the one-shot backtest; never adjusted
after seeing results):
  universe        = the same 18-name mega/growth scan universe the daily
                    form was tested on (head-to-head comparability)
  rebalance       = first trading day of each calendar month
  ranking         = proximity over the trailing 252 daily bars; names
                    with < 252 bars are excluded from the rank
  selection       = top ceil(30% of ranked names), long-only
  risk            = 0.5% of equity per name (same as the daily form)
  exits           = max_hold 126 trading days; stop 0.80 x entry;
                    target 1.50 x entry
  re-entry        = one proposal per symbol per month; symbols already
                    held are skipped by the engine (a name persistently
                    in the top bucket re-enters after its 6-month exit —
                    the overlapping-portfolio structure, approximated
                    under one-position-per-symbol)

ADOPTION GATE (pre-registered): this form may join the live roster ONLY
if its one-shot replay verdict is EDGE_DETECTED under the unchanged
honesty gates (DSR >= 0.95 etc.). Any other outcome: the result is
recorded and the roster does not change. It is deliberately NOT
registered in `registry._build_suite`, and its runtime id is distinct
from the live strategy's so its backtest can never join to (or pollute)
FIFTY_TWO_WEEK_HIGH's track record.
"""
from __future__ import annotations

import math
from collections.abc import AsyncIterator
from dataclasses import dataclass

import structlog

from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    StrategyBase,
    TradeProposal,
)

log = structlog.get_logger("strategy.fifty_two_week_high_xs")


@dataclass(slots=True)
class FiftyTwoWeekHighXSConfig:
    lookback: int = 252            # trailing year for the 52-week high
    top_fraction: float = 0.30     # GH "winners" bucket
    max_hold_days: int = 126       # ~6 months in trading days
    stop_frac: float = 0.80        # catastrophe stop (time exit dominates)
    target_frac: float = 1.50      # far target, rarely binding
    base_risk_per_trade_pct: float = 0.005


class FiftyTwoWeekHighXSStrategy(StrategyBase):
    id = "FIFTY_TWO_WEEK_HIGH_XS"
    sleeve_pct = 0.06
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: FiftyTwoWeekHighXSConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or FiftyTwoWeekHighXSConfig()
        self.universe: list[str] = list(universe or [])
        # In-memory month key is sufficient: this strategy exists only for
        # the single-process replay (see module docstring).
        self._emitted_month: str | None = None

    async def warmup(self, ctx: PlatformCtx) -> None:
        log.debug("52wk_xs.warmup", symbols=len(self.universe))

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        return None

    @staticmethod
    def rank_by_proximity(
        closes_highs: dict[str, tuple[float, float]]
    ) -> list[tuple[str, float]]:
        """Pure ranking helper: {symbol: (close, high_52w)} -> descending
        (symbol, proximity) list. Non-positive highs are excluded."""
        ranked = [
            (sym, close / high)
            for sym, (close, high) in closes_highs.items()
            if high > 0
        ]
        ranked.sort(key=lambda p: p[1], reverse=True)
        return ranked

    @staticmethod
    def top_k_for(n_ranked: int, top_fraction: float) -> int:
        """GH winners-bucket size: ceil(fraction * n), at least 1 when any
        names ranked at all."""
        if n_ranked <= 0:
            return 0
        return max(1, math.ceil(top_fraction * n_ranked))

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        cfg = self.config
        t = self.begin_tick_thoughts()
        try:
            if not self.universe:
                t.block("universe empty — no symbols configured")
                return
            month_key = ctx.now.strftime("%Y-%m")
            if self._emitted_month == month_key:
                t.block(f"already formed the {month_key} portfolio")
                return

            closes_highs: dict[str, tuple[float, float]] = {}
            for sym in self.universe:
                t.scanned()
                bars = ctx.market_data.daily_bars_cached(sym, cfg.lookback + 5)
                if len(bars) < cfg.lookback:
                    t.skip(
                        sym, "history",
                        f"{sym} only {len(bars)} daily bars (<{cfg.lookback})",
                    )
                    continue
                window = bars[-cfg.lookback:]
                high_52w = max(float(b.high) for b in window)
                closes_highs[sym] = (float(window[-1].close), high_52w)

            ranked = self.rank_by_proximity(closes_highs)
            if not ranked:
                t.block("no names with enough history to rank")
                return
            top_k = self.top_k_for(len(ranked), cfg.top_fraction)
            winners = ranked[:top_k]

            # The month is FORMED once ranking succeeds — held names are
            # skipped downstream by the engine without burning the month.
            self._emitted_month = month_key

            for sym, proximity in winners:
                close, high_52w = closes_highs[sym]
                stop = close * cfg.stop_frac
                target = close * cfg.target_frac
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(
                    sym,
                    f"{sym} BUY — rank top-{top_k}/{len(ranked)} "
                    f"({proximity * 100:.1f}% of 52-wk high)",
                )
                yield TradeProposal(
                    strategy_id=self.id,
                    tenant_id=ctx.tenant_id,
                    symbol=sym,
                    side="BUY",
                    size_hint=SizeHint.by_equity_pct(
                        cfg.base_risk_per_trade_pct
                    ),
                    bracket=BracketSpec(
                        entry_price=close,
                        stop_price=round(stop, 4),
                        target_price=round(target, 4),
                        max_hold_seconds=cfg.max_hold_days * 86400,
                        stop_limit_offset_bps=50.0,
                    ),
                    rationale=(
                        f"52wkXS BUY {sym} close={close:.2f} "
                        f"prox={proximity:.3f} high52w={high_52w:.2f} "
                        f"rank<=top{top_k}/{len(ranked)}"
                    ),
                    confidence=0.55,
                    proposed_at=ctx.now,
                    extra={
                        "proximity": proximity,
                        "high_52w": high_52w,
                        "rank_universe": len(ranked),
                        "top_k": top_k,
                    },
                )
        finally:
            self.end_tick_thoughts(t)

    def health(self) -> dict[str, object]:
        return {
            "id": self.id,
            "last_emit_at": (
                self.last_emit_at.isoformat() if self.last_emit_at else None
            ),
            "n_emitted": self.n_emitted,
            "n_open": self.n_open,
            "errors_24h": self.errors_24h,
            "tracked_symbols": len(self.universe),
        }
