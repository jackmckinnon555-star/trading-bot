"""DONCHIAN_SWING — multi-day Donchian channel breakout (P.60.E).

Momentum DOES work at the multi-day swing horizon (unlike the cut
intraday mega-cap momentum, which mean-reverted). Go long on a daily
close above the N-day high in an up-trend, short below the N-day low in a
down-trend; ride a fixed protective bracket. Low win-rate / high
reward-multiple — the deliberate INVERSE of RSI2_REVERSION's high-WR /
low-RR, so the two sleeves hedge each other (mean-reversion bleeds in
trends; trend bleeds in chop).

Basis: Donchian (1960s) + the Turtle system (1980s) + Faber (2007). The
SMA-50 trend filter is the documented improvement over the raw channel
breakout (cuts counter-trend false breaks).

**De-scoped (P.60 audit):** the classic Turtle trails the stop to the
opposite N-day channel, but there is NO broker stop-amendment path in
this platform (only submit_bracket / close). So the protective stop is
FIXED at entry (`atr_stop_mult`×daily-ATR) and the position rides a wide
ATR target + a multi-week max-hold — gap-through risk between daily bars
is real and unhedged, which is acceptable for a small-sleeve swing book.

Timeframe = MULTI_DAY (daily bars + in-strategy daily ATR — the live
`MarketData.atr()` is 5-min-scale). Bidirectional; one entry per symbol
per day. Backtestable via the P.60.B daily bar-replay harness.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date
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

log = structlog.get_logger("strategy.donchian_swing")

ET = ZoneInfo("America/New_York")


@dataclass(slots=True)
class DonchianSwingConfig:
    channel_days: int = 20          # breakout lookback (excl. today)
    sma_trend: int = 50             # trend filter
    atr_period: int = 14
    atr_stop_mult: float = 2.0      # fixed protective stop
    atr_target_mult: float = 5.0    # wide — let the trend run (R:R ~2.5)
    max_hold_days: int = 20
    base_risk_per_trade_pct: float = 0.005
    max_spread_bps: float = 8.0
    emit_after_et: dtime = dtime(10, 0)   # after the open settles
    emit_until_et: dtime = dtime(15, 30)
    regime_blacklist: tuple[str, ...] = ("RISK_OFF", "CRASH")


class DonchianSwingStrategy(StrategyBase):
    id = "DONCHIAN_SWING"
    sleeve_pct = 0.08
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: DonchianSwingConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or DonchianSwingConfig()
        self.universe: list[str] = list(universe or [])
        self._emitted_today: dict[str, date] = {}

    async def warmup(self, ctx: PlatformCtx) -> None:
        # P.60.E — daily-cache-only: reads daily_bars_cached (filled by the
        # lifespan daily_cache loop over daily_cache_symbols), never the
        # intraday websocket. It deliberately does NOT subscribe its
        # universe — that would push the WS subscription past the
        # ~30-symbol Alpaca free-plan cap.
        log.debug("donchian.warmup_daily_cache_only", symbols=len(self.universe))

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        await self._apply_tuned_overrides_if_changed(ctx, config=self.config)

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        cfg = self.config
        t = self.begin_tick_thoughts()
        try:
            if not self.universe:
                t.block("universe empty — no symbols configured")
                return
            if ctx.regime is not None and ctx.regime in cfg.regime_blacklist:
                t.block(f"regime {ctx.regime} blacklisted (disorderly selloff)")
                return
            now_et = ctx.now.astimezone(ET)
            if now_et.weekday() >= 5:
                t.block("weekend — no RTH session")
                return
            if not (cfg.emit_after_et <= now_et.time() <= cfg.emit_until_et):
                t.block(
                    f"outside entry window {cfg.emit_after_et.strftime('%H:%M')}-"
                    f"{cfg.emit_until_et.strftime('%H:%M')} ET"
                )
                return
            today = now_et.date()
            need = max(cfg.sma_trend, cfg.channel_days) + 1

            for sym in self.universe:
                t.scanned()
                if self._emitted_today.get(sym) == today:
                    t.skip(sym, "one_per_day", f"{sym} already traded today")
                    continue

                bars = ctx.market_data.daily_bars_cached(sym, need + 10)
                if len(bars) < need:
                    t.skip(sym, "history", f"{sym} only {len(bars)} daily bars")
                    continue
                closes = [float(b.close) for b in bars]
                highs = [float(b.high) for b in bars]
                lows = [float(b.low) for b in bars]
                close = closes[-1]
                sma50 = sum(closes[-cfg.sma_trend:]) / cfg.sma_trend
                # N-day channel EXCLUDING today's bar.
                ch_high = max(highs[-(cfg.channel_days + 1):-1])
                ch_low = min(lows[-(cfg.channel_days + 1):-1])

                side: str | None = None
                if close > ch_high and close > sma50:
                    side = "BUY"
                elif close < ch_low and close < sma50:
                    side = "SELL"
                if side is None:
                    t.skip(
                        sym, "no_breakout",
                        f"{sym} {close:.2f} inside {cfg.channel_days}d channel "
                        f"[{ch_low:.2f}, {ch_high:.2f}] or against SMA{cfg.sma_trend}",
                    )
                    continue

                atr = _daily_atr(bars, cfg.atr_period)
                if atr is None or atr <= 0:
                    t.skip(sym, "atr", f"{sym} no usable daily ATR")
                    continue

                spread_bps = self._median_spread_bps(sym, ctx)
                if spread_bps is not None and spread_bps > cfg.max_spread_bps:
                    t.skip(
                        sym, "spread",
                        f"{sym} spread {spread_bps:.1f}bps > {cfg.max_spread_bps:.0f}",
                    )
                    continue

                if side == "BUY":
                    stop = close - cfg.atr_stop_mult * atr
                    target = close + cfg.atr_target_mult * atr
                else:
                    stop = close + cfg.atr_stop_mult * atr
                    target = close - cfg.atr_target_mult * atr

                self._emitted_today[sym] = today
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(
                    sym,
                    f"{sym} {side} — broke {cfg.channel_days}d "
                    f"{'high' if side == 'BUY' else 'low'} "
                    f"{'above' if side == 'BUY' else 'below'} SMA{cfg.sma_trend}",
                )
                yield TradeProposal(
                    strategy_id=self.id,
                    tenant_id=ctx.tenant_id,
                    symbol=sym,
                    side=side,
                    size_hint=SizeHint.by_equity_pct(cfg.base_risk_per_trade_pct),
                    bracket=BracketSpec(
                        entry_price=close,
                        stop_price=round(stop, 4),
                        target_price=round(target, 4),
                        max_hold_seconds=cfg.max_hold_days * 86400,
                        stop_limit_offset_bps=50.0,
                    ),
                    rationale=(
                        f"donchian {side} {sym} close={close:.2f} "
                        f"ch=[{ch_low:.2f},{ch_high:.2f}] sma50={sma50:.2f} "
                        f"atr={atr:.2f} R={cfg.atr_target_mult / cfg.atr_stop_mult:.1f}"
                    ),
                    confidence=0.55,
                    proposed_at=ctx.now,
                    extra={
                        "channel_high": ch_high,
                        "channel_low": ch_low,
                        "sma50": sma50,
                        "daily_atr": atr,
                        "regime_at_entry": ctx.regime,
                    },
                )
        finally:
            self.end_tick_thoughts(t)

    def _median_spread_bps(self, symbol: str, ctx: PlatformCtx) -> float | None:
        fn = getattr(ctx.market_data, "median_spread_bps", None)
        if fn is None:
            return None
        try:
            v = fn(symbol)
            return float(v) if v is not None else None
        except Exception:
            return None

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
