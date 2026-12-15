"""LOW_VOL_FACTOR — defensive low-volatility factor tilt (P.60.E).

Each month, hold the lowest-realized-volatility names in the large-cap
universe (a mild up-trend filter excludes low-vol-because-dead names).
The low-volatility anomaly — low-vol stocks earn higher risk-adjusted
returns than high-vol stocks, contradicting CAPM — is one of the most
robust documented factor premia (Baker-Bradley-Wurgler 2011; Frazzini-
Pedersen "Betting Against Beta" 2014). Defensive, high-Sharpe, steady —
the profile the operator asked for; orthogonal to the momentum/trend
sleeves (it tilts toward boring names, not the movers).

Monthly rank-and-hold (BUY bottom-K by realized vol + ~35-day max-hold;
one-per-symbol guard avoids churn). Backtestable via the P.60.B harness.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import time as dtime
from statistics import pstdev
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

log = structlog.get_logger("strategy.low_vol_factor")

ET = ZoneInfo("America/New_York")


@dataclass(slots=True)
class LowVolFactorConfig:
    vol_lookback_days: int = 63     # ~3 months realized vol
    trend_sma: int = 100            # exclude down-trending (dead) names
    top_k: int = 3                  # hold the K lowest-vol eligible names
    catastrophe_stop_pct: float = 0.10
    max_hold_days: int = 35
    base_risk_per_trade_pct: float = 0.005
    emit_after_et: dtime = dtime(10, 0)
    emit_until_et: dtime = dtime(15, 30)
    regime_blacklist: tuple[str, ...] = ("RISK_OFF", "CRASH")


def _realized_vol(closes: list[float], lookback: int) -> float | None:
    if len(closes) < lookback + 1:
        return None
    window = closes[-(lookback + 1):]
    rets = [
        (window[i] - window[i - 1]) / window[i - 1]
        for i in range(1, len(window))
        if window[i - 1] > 0
    ]
    if len(rets) < 2:
        return None
    return pstdev(rets)


class LowVolFactorStrategy(StrategyBase):
    id = "LOW_VOL_FACTOR"
    sleeve_pct = 0.06
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: LowVolFactorConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or LowVolFactorConfig()
        self.universe: list[str] = list(universe or [])
        self._last_rebalance: tuple[int, int] | None = None

    async def warmup(self, ctx: PlatformCtx) -> None:
        # P.60.E — daily-cache-only: reads daily_bars_cached (filled by the
        # lifespan daily_cache loop over daily_cache_symbols), never the
        # intraday websocket. The large-cap universe is deliberately NOT
        # WS-subscribed here — it overlaps the core momentum/ORB names
        # already streamed; adding more would risk the ~30-symbol cap.
        log.debug("low_vol.warmup_daily_cache_only", symbols=len(self.universe))
        # P.62 — restore the persisted rebalance month so a mid-month restart
        # doesn't re-emit a rotation (no-op without a repo, e.g. backtests).
        self._last_rebalance = await self._load_last_rebalance(ctx)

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

            need = max(cfg.trend_sma, cfg.vol_lookback_days) + 1
            scored: list[tuple[str, float, float, float]] = []  # sym, vol, close, atr
            for sym in self.universe:
                bars = ctx.market_data.daily_bars_cached(sym, need + 10)
                if len(bars) < need:
                    continue
                closes = [float(b.close) for b in bars]
                sma = sum(closes[-cfg.trend_sma:]) / cfg.trend_sma
                if closes[-1] <= sma:
                    continue  # down-trend filter — skip dead/falling names
                vol = _realized_vol(closes, cfg.vol_lookback_days)
                atr = _daily_atr(bars, 14)
                if vol is None or atr is None or atr <= 0:
                    continue
                scored.append((sym, vol, closes[-1], atr))

            if not scored:
                self._last_rebalance = ym
                await self._persist_last_rebalance(ctx, ym)  # P.62
                t.block("no eligible (up-trending) name with enough history")
                return
            scored.sort(key=lambda x: x[1])  # ascending vol — lowest first
            winners = scored[: cfg.top_k]
            t.scanned(len(scored))
            self._last_rebalance = ym
            await self._persist_last_rebalance(ctx, ym)  # P.62
            held = set(ctx.open_positions or {})
            for sym, vol, close, atr in winners:
                if sym in held:
                    continue
                stop = close * (1.0 - cfg.catastrophe_stop_pct)
                target = close * (1.0 + 4.0 * cfg.catastrophe_stop_pct)
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(sym, f"{sym} BUY — realized vol {vol:.4f} (lowest-{cfg.top_k})")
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
                        f"low_vol BUY {sym} realized_vol={vol:.4f} close={close:.2f} "
                        f"lowest-{cfg.top_k}"
                    ),
                    confidence=0.6,
                    proposed_at=ctx.now,
                    extra={
                        "realized_vol": vol,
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
        }
