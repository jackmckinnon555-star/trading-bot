"""CROSS_ASSET_DUAL_MOM — Antonacci dual-momentum (GEM) (P.60.E).

Global Equities Momentum: each month, hold the strongest equity proxy
(relative momentum between SPY and EFA) IF its 12-month absolute momentum
is positive; otherwise rotate into BONDS (the safe asset). The defensive
bond rotation in equity downtrends is a REAL hedge — this is the best
macro diversifier in the roster (it's long bonds/gold exactly when the
equity-style strategies are bleeding).

Basis: Antonacci, *Dual Momentum Investing* (2014) — combining absolute
(time-series) + relative (cross-sectional) momentum at the 12-month
horizon. Always invested (equity or safe asset), top-1, monthly, very low
turnover. Modelled like ETF_ROTATION (monthly BUY + ~35-day max-hold; the
one-per-symbol guard avoids churn when the holding is unchanged).
Backtestable via the P.60.B daily bar-replay harness.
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

log = structlog.get_logger("strategy.cross_asset_dual_mom")

ET = ZoneInfo("America/New_York")


@dataclass(slots=True)
class CrossAssetDualMomConfig:
    lookback_days: int = 252       # 12-month momentum
    catastrophe_stop_pct: float = 0.12
    max_hold_days: int = 35
    base_risk_per_trade_pct: float = 0.005
    emit_after_et: dtime = dtime(10, 0)
    emit_until_et: dtime = dtime(15, 30)
    # never blacklisted — the whole point is to rotate to bonds in selloffs.
    equity_symbols: tuple[str, ...] = ("SPY", "EFA")
    safe_symbol: str = "TLT"


class CrossAssetDualMomStrategy(StrategyBase):
    id = "CROSS_ASSET_DUAL_MOM"
    sleeve_pct = 0.08
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        config: CrossAssetDualMomConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or CrossAssetDualMomConfig()
        self.universe: list[str] = list(self.config.equity_symbols) + [
            self.config.safe_symbol
        ]
        self._last_rebalance: tuple[int, int] | None = None

    async def warmup(self, ctx: PlatformCtx) -> None:
        # P.60.E — daily-cache-only: reads daily_bars_cached (filled by the
        # lifespan daily_cache loop over daily_cache_symbols), never the
        # intraday websocket. SPY/EFA/TLT are deliberately NOT WS-subscribed
        # — that would push the subscription past the ~30-symbol Alpaca
        # free-plan cap.
        log.debug("cross_asset.warmup_daily_cache_only", symbols=len(self.universe))
        # P.62 — restore the persisted rebalance month so a mid-month restart
        # doesn't re-emit a rotation (no-op without a repo, e.g. backtests).
        self._last_rebalance = await self._load_last_rebalance(ctx)

    def _ret(self, ctx: PlatformCtx, sym: str) -> tuple[float, float, float] | None:
        """(trailing_return, last_close, daily_atr) or None if thin history."""
        bars = ctx.market_data.daily_bars_cached(sym, self.config.lookback_days + 10)
        if len(bars) < self.config.lookback_days + 1:
            return None
        closes = [float(b.close) for b in bars]
        ref = closes[-(self.config.lookback_days + 1)]
        if ref <= 0:
            return None
        atr = _daily_atr(bars, 14)
        if atr is None or atr <= 0:
            return None
        return ((closes[-1] - ref) / ref, closes[-1], atr)

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        cfg = self.config
        t = self.begin_tick_thoughts()
        try:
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

            # Relative momentum among equities.
            eq = []
            for sym in cfg.equity_symbols:
                r = self._ret(ctx, sym)
                if r is not None:
                    eq.append((sym, *r))
            if not eq:
                t.block("equity proxies have insufficient history")
                return
            t.scanned(len(eq))
            eq.sort(key=lambda x: x[1], reverse=True)
            best_sym, best_ret, best_close, best_atr = eq[0]

            self._last_rebalance = ym
            await self._persist_last_rebalance(ctx, ym)  # P.62
            # Absolute momentum: hold the best equity only if its 12-mo
            # return is positive; otherwise rotate to the safe asset.
            if best_ret > 0:
                pick, ret, close, _atr = best_sym, best_ret, best_close, best_atr
                reason = f"equity momentum positive ({best_sym} {best_ret:+.1%})"
            else:
                safe = self._ret(ctx, cfg.safe_symbol)
                if safe is None:
                    t.block("equity momentum negative + safe asset thin — cash")
                    return
                pick, (ret, close, _atr) = cfg.safe_symbol, safe
                reason = (
                    f"equity momentum negative ({best_sym} {best_ret:+.1%}) → "
                    f"defensive {cfg.safe_symbol}"
                )

            if ctx.open_positions and pick in ctx.open_positions:
                t.skip(pick, "held", f"{pick} already held — no rotation needed")
                return

            stop = close * (1.0 - cfg.catastrophe_stop_pct)
            target = close * (1.0 + 4.0 * cfg.catastrophe_stop_pct)
            self.last_emit_at = ctx.now
            self.n_emitted += 1
            t.emit(pick, f"{pick} BUY — {reason}")
            yield TradeProposal(
                strategy_id=self.id,
                tenant_id=ctx.tenant_id,
                symbol=pick,
                side="BUY",
                size_hint=SizeHint.by_equity_pct(cfg.base_risk_per_trade_pct),
                bracket=BracketSpec(
                    entry_price=close,
                    stop_price=round(stop, 4),
                    target_price=round(target, 4),
                    max_hold_seconds=cfg.max_hold_days * 86400,
                    stop_limit_offset_bps=50.0,
                ),
                rationale=f"dual_momentum BUY {pick} ret={ret:+.4f} — {reason}",
                confidence=0.6,
                proposed_at=ctx.now,
                extra={
                    "trailing_return": ret,
                    "is_defensive": pick == cfg.safe_symbol,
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
        }
