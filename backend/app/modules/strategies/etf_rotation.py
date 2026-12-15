"""ETF_ROTATION — monthly sector-ETF relative-strength rotation (P.60.E).

Hold the top-K of the 11 SPDR sector ETFs by trailing 3-month total
return, rebalanced monthly, with an ABSOLUTE-momentum filter (only buy a
selected ETF if its 63-day return is positive — Antonacci dual-momentum;
avoids buying "the best of a falling market"). Cross-sectional momentum
PERSISTS at the multi-week-to-month horizon (Jegadeesh-Titman 1993;
Moskowitz-Grinblatt 1999 industry momentum) — the horizon where momentum
works, unlike the cut intraday mega-cap momentum.

Implementation note: a textbook rotation SELLS dropped holdings and BUYS
entrants. This platform's strategies OPEN bracketed positions (a SELL
proposal would open a short, not close a long), so rotation is modelled
as a **monthly BUY of the current top-K** with a ~35-day max-hold — each
holding auto-closes (orchestrator max-hold) just before the next
rebalance, and the one-per-symbol guard prevents double-holding when an
ETF stays in the top-K. Low turnover, long-only, orthogonal to every
intraday strategy. Backtestable via the P.60.B daily bar-replay harness
(the monthly cadence + max-hold both replay cleanly).
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import time as dtime
from zoneinfo import ZoneInfo

import structlog

from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    StrategyBase,
    TradeProposal,
)
from app.modules.strategies.rsi2_reversion import _daily_atr

log = structlog.get_logger("strategy.etf_rotation")

ET = ZoneInfo("America/New_York")

SPDR_SECTORS = (
    "XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC",
)


@dataclass(slots=True)
class ETFRotationConfig:
    lookback_days: int = 63        # trailing 3-month return
    top_k: int = 3
    atr_period: int = 14
    catastrophe_stop_pct: float = 0.10   # wide — this is a hold, not a scalp
    max_hold_days: int = 35              # ~ one rebalance cycle
    base_risk_per_trade_pct: float = 0.005
    emit_after_et: dtime = dtime(10, 0)
    emit_until_et: dtime = dtime(15, 30)
    regime_blacklist: tuple[str, ...] = ("RISK_OFF", "CRASH")


class ETFRotationStrategy(StrategyBase):
    id = "ETF_ROTATION"
    sleeve_pct = 0.08
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: ETFRotationConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or ETFRotationConfig()
        self.universe: list[str] = list(universe or SPDR_SECTORS)
        self._last_rebalance: tuple[int, int] | None = None  # (year, month)

    async def warmup(self, ctx: PlatformCtx) -> None:
        # P.60.E — daily-cache-only: reads daily_bars_cached (filled by the
        # lifespan daily_cache loop over daily_cache_symbols), never the
        # intraday websocket. The 11 SPDR sectors are deliberately NOT
        # WS-subscribed — that would push the subscription past the
        # ~30-symbol Alpaca free-plan cap.
        log.debug("etf_rotation.warmup_daily_cache_only", symbols=len(self.universe))

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        cfg = self.config
        t = self.begin_tick_thoughts()
        try:
            if not self.universe:
                t.block("universe empty")
                return
            if ctx.regime is not None and ctx.regime in cfg.regime_blacklist:
                t.block(f"regime {ctx.regime} blacklisted")
                return
            now_et = ctx.now.astimezone(ET)
            if now_et.weekday() >= 5:
                t.block("weekend")
                return
            if not (cfg.emit_after_et <= now_et.time() <= cfg.emit_until_et):
                t.block("outside entry window")
                return
            ym = (now_et.year, now_et.month)
            if self._last_rebalance == ym:
                t.block(f"already rebalanced for {ym[0]}-{ym[1]:02d}")
                return

            # Rank the universe by trailing return; apply the absolute-mom
            # filter (only positive-trend ETFs are eligible).
            scored: list[tuple[str, float, float, float]] = []  # sym, ret, close, atr
            for sym in self.universe:
                bars = ctx.market_data.daily_bars_cached(sym, cfg.lookback_days + 10)
                if len(bars) < cfg.lookback_days + 1:
                    continue
                closes = [float(b.close) for b in bars]
                ret = (closes[-1] - closes[-(cfg.lookback_days + 1)]) / closes[
                    -(cfg.lookback_days + 1)
                ]
                atr = _daily_atr(bars, cfg.atr_period)
                if atr is None or atr <= 0:
                    continue
                scored.append((sym, ret, closes[-1], atr))

            if not scored:
                t.block("no ETF has enough history yet")
                return

            scored.sort(key=lambda x: x[1], reverse=True)
            winners = [s for s in scored[: cfg.top_k] if s[1] > 0]  # abs-mom filter
            t.scanned(len(scored))
            if not winners:
                t.block(
                    "no positive-momentum ETF in the top-K — staying in cash "
                    "(absolute-momentum filter)"
                )
                # mark rebalanced so we don't re-evaluate every tick this month
                self._last_rebalance = ym
                return

            self._last_rebalance = ym
            held = set(ctx.open_positions or {})
            for sym, ret, close, atr in winners:
                if sym in held:
                    continue  # already holding from last cycle
                stop = close * (1.0 - cfg.catastrophe_stop_pct)
                target = close * (1.0 + 5.0 * cfg.catastrophe_stop_pct)  # far; hold rides max-hold
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(sym, f"{sym} BUY — 3-mo return {ret:+.1%} (top-{cfg.top_k})")
                yield TradeProposal(
                    strategy_id=self.id,
                    tenant_id=ctx.tenant_id,
                    symbol=sym,
                    side="BUY",
                    size_hint=SizeHint.by_equity_pct(cfg.base_risk_per_trade_pct),
                    bracket=BracketSpec(
                        entry_price=close,
                        stop_price=round(stop, 4),
                        target_price=round(target, 4),
                        max_hold_seconds=cfg.max_hold_days * 86400,
                        stop_limit_offset_bps=50.0,
                    ),
                    rationale=(
                        f"etf_rotation BUY {sym} ret63={ret:+.4f} close={close:.2f} "
                        f"top{cfg.top_k} abs_mom>0"
                    ),
                    confidence=0.6,
                    proposed_at=ctx.now,
                    extra={
                        "trailing_return": ret,
                        "rank_universe_size": len(scored),
                        "regime_at_entry": ctx.regime,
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
            "last_rebalance": (
                f"{self._last_rebalance[0]}-{self._last_rebalance[1]:02d}"
                if self._last_rebalance else None
            ),
        }
