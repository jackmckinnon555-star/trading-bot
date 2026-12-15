"""RSI2_REVERSION — Connors 2-period RSI daily mean-reversion (P.60.E).

The structural INVERSE of the cut intraday momentum: high win-rate /
low reward-multiple, buying short-term weakness in an up-trend and
exiting back to the short-term mean. Where momentum bought the
most-extended name (and got chopped), this buys the most-OVERSOLD name
in an established trend.

  * Long  when close > SMA200 (up-trend) AND RSI-2 < `rsi_buy_below`
          (default 5 — deeply oversold pullback). Target = SMA-5 (the
          short-term mean); stop a wide `atr_stop_mult`×ATR below.
  * Short — LONG-ONLY by default (P.61). The symmetric short leg (close <
          SMA200 AND RSI-2 > `rsi_sell_above`) is gated behind
          `enable_short` (default False) because short-side equity
          mean-reversion is structurally unpaid; see the config-block
          note. Set `enable_short=True` to re-enable it.

Empirical basis: Connors & Alvarez, *Short Term Trading Strategies That
Work* (2008) — the RSI-2 + 200-day-trend filter shows robust positive
expectancy on S&P names; it survives in liquid ETFs as a
liquidity-provision premium, not a forecasting edge. The edge has
DECAYED since publication, so LIVE promotion should require a higher
backtest-Sharpe floor (≥0.7) — handled by PromotionGate config, not here.

Timeframe = MULTI_DAY: it reads DAILY bars (`daily_bars_cached`) and
computes its own DAILY ATR (the live `MarketData.atr()` is 5-min-scale
and would make the stop ~78× too tight). One entry per symbol per day;
exits ride the bracket (stop / SMA-5 target / max-hold).

Gates (each removes a failure mode):
  1. Regime      — skip RISK_OFF (RSI-2 longs break in disorderly selloffs).
  2. Weekday/RTH — entries 09:45-15:30 ET, weekdays only.
  3. History     — need ≥ `sma_long` daily bars for the trend filter.
  4. Trend+RSI   — the long predicate above (short opt-in via enable_short).
  5. Daily ATR   — must be positive (sizing + stop).
  6. Spread      — skip names over `max_spread_bps` (no-op in backtest).
  7. One-per-day — at most one entry per symbol per session.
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

log = structlog.get_logger("strategy.rsi2_reversion")

ET = ZoneInfo("America/New_York")


# ───────────────────────── config ─────────────────────────


@dataclass(slots=True)
class RSI2ReversionConfig:
    rsi_period: int = 2
    rsi_buy_below: float = 5.0      # deeply oversold
    rsi_sell_above: float = 95.0    # deeply overbought
    # P.61 — LONG-ONLY by default. The symmetric short leg is structurally
    # unpaid in equities: the equity risk premium / upward drift works against
    # any short, hard-to-borrow + squeeze asymmetry tax it, and "overbought in a
    # downtrend" names are disproportionately genuine deterioration (falling
    # knives), not mean-reverting noise. On the 5yr daily replay the short leg
    # lost -$3,086 (36% WR) while the long leg made +$2,773 (60% WR); disabling
    # it lifted net Sharpe -0.30 → +4.97 and DSR 0.07 → 0.91 (still below the
    # promotion bar — RSI2 stays OBSERVING — but a real, non-overfit structural
    # improvement: it removes a money-losing leg on an a-priori economic basis,
    # not a parameter scan). Set True only to re-test the both-sided variant.
    enable_short: bool = False
    sma_long: int = 200             # trend filter
    sma_short: int = 5              # mean-reversion target
    atr_period: int = 14
    atr_stop_mult: float = 2.5      # wide — reversion needs room
    min_target_atr: float = 1.0     # target at least 1×ATR away from entry
    max_hold_days: int = 3
    base_risk_per_trade_pct: float = 0.005
    max_spread_bps: float = 8.0     # large-caps only
    # Entry window (ET) — avoid the open/close auctions.
    emit_after_et: dtime = dtime(9, 45)
    emit_until_et: dtime = dtime(15, 30)
    # Mean-reversion works in every regime EXCEPT a disorderly selloff.
    regime_blacklist: tuple[str, ...] = ("RISK_OFF", "CRASH")


# ───────────────────────── strategy ─────────────────────────


class RSI2ReversionStrategy(StrategyBase):
    id = "RSI2_REVERSION"
    sleeve_pct = 0.10
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: RSI2ReversionConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or RSI2ReversionConfig()
        self.universe: list[str] = list(universe or [])
        self._emitted_today: dict[str, date] = {}

    async def warmup(self, ctx: PlatformCtx) -> None:
        # P.60.E — daily-cache-only: reads daily_bars_cached (filled by the
        # lifespan daily_cache loop over daily_cache_symbols), never the
        # intraday websocket. It deliberately does NOT subscribe its
        # universe (large-caps + index ETFs) — doing so would push the WS
        # subscription past the ~30-symbol Alpaca free-plan cap.
        log.debug("rsi2.warmup_daily_cache_only", symbols=len(self.universe))

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        await self._apply_tuned_overrides_if_changed(ctx, config=self.config)

    # ─────────────────────── proposal emit ───────────────────────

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

            for sym in self.universe:
                t.scanned()
                if self._emitted_today.get(sym) == today:
                    t.skip(sym, "one_per_day", f"{sym} already traded today")
                    continue

                bars = ctx.market_data.daily_bars_cached(sym, cfg.sma_long + 10)
                closes = [float(b.close) for b in bars]
                if len(closes) < cfg.sma_long + 1:
                    t.skip(
                        sym, "history",
                        f"{sym} only {len(closes)} daily bars "
                        f"(<{cfg.sma_long + 1})",
                    )
                    continue

                close = closes[-1]
                sma200 = sum(closes[-cfg.sma_long:]) / cfg.sma_long
                sma5 = sum(closes[-cfg.sma_short:]) / cfg.sma_short
                rsi = _wilder_rsi(closes, cfg.rsi_period)
                if rsi is None:
                    t.skip(sym, "rsi", f"{sym} RSI-2 unavailable")
                    continue

                side: str | None = None
                if close > sma200 and rsi < cfg.rsi_buy_below:
                    side = "BUY"
                elif (
                    cfg.enable_short
                    and close < sma200
                    and rsi > cfg.rsi_sell_above
                ):
                    # P.61 — short leg disabled by default (structurally unpaid).
                    side = "SELL"
                if side is None:
                    t.skip(
                        sym, "no_signal",
                        f"{sym} RSI-2 {rsi:.1f} not extreme "
                        f"(trend {'up' if close > sma200 else 'down'})",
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
                    target = max(sma5, close + cfg.min_target_atr * atr)
                else:
                    stop = close + cfg.atr_stop_mult * atr
                    target = min(sma5, close - cfg.min_target_atr * atr)
                if abs(close - stop) <= 0 or (target - close) * (1 if side == "BUY" else -1) <= 0:
                    t.skip(sym, "degenerate", f"{sym} degenerate bracket")
                    continue

                self._emitted_today[sym] = today
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(
                    sym,
                    f"{sym} {side} — RSI-2 {rsi:.1f}, "
                    f"{'oversold in uptrend' if side == 'BUY' else 'overbought in downtrend'}, "
                    f"target SMA-5 {sma5:.2f}",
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
                        f"rsi2 {side} {sym} close={close:.2f} rsi2={rsi:.1f} "
                        f"sma200={sma200:.2f} sma5={sma5:.2f} atr={atr:.2f}"
                    ),
                    confidence=0.6,
                    proposed_at=ctx.now,
                    extra={
                        "rsi2": rsi,
                        "sma200": sma200,
                        "sma5": sma5,
                        "daily_atr": atr,
                        "regime_at_entry": ctx.regime,
                    },
                )
        finally:
            self.end_tick_thoughts(t)

    # ─────────────────────── helpers ───────────────────────

    def _median_spread_bps(self, symbol: str, ctx: PlatformCtx) -> float | None:
        md = ctx.market_data
        fn = getattr(md, "median_spread_bps", None)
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


# ───────────────────────── pure indicators ─────────────────────────


def _wilder_rsi(closes: list[float], period: int) -> float | None:
    """Wilder-smoothed RSI over a close series. Returns None when there
    aren't enough bars. For period=2 this is Connors' RSI-2."""
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [d if d > 0 else 0.0 for d in deltas]
    losses = [-d if d < 0 else 0.0 for d in deltas]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def _daily_atr(bars, period: int) -> float | None:
    """ATR over the last `period` DAILY bars (True Range = max of
    high-low, |high-prev_close|, |low-prev_close|). Computed in-strategy
    because the live MarketData.atr() is 5-min-scale."""
    if len(bars) < 2:
        return None
    trs: list[float] = []
    for i in range(1, len(bars)):
        h, lo, pc = float(bars[i].high), float(bars[i].low), float(bars[i - 1].close)
        trs.append(max(h - lo, abs(h - pc), abs(lo - pc)))
    window = trs[-period:]
    return sum(window) / len(window) if window else None
