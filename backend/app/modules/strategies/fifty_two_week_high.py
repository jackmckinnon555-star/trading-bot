"""FIFTY_TWO_WEEK_HIGH — nearness-to-52-week-high momentum (P.73.E / p46.0
new angle).

George & Hwang (2004, *Journal of Finance*) showed that a stock's
NEARNESS to its 52-week high predicts future returns better than
generic price momentum: names trading near their 52-week high tend to
continue up (an anchoring/under-reaction effect), and the signal
subsumes much of traditional momentum. This is the roster's only
52-week-high strategy and is distinct from DONCHIAN's short (20-day)
channel breakout.

Implemented as a DAILY per-symbol entry (not a monthly top-K rotation)
so it fires often enough to actually earn conviction under the
trade-count graduation gate — a monthly rotation would be a zombie that
can never reach the sample floor (the reason LOW_VOL / CROSS_ASSET were
noted as un-graduatable in P.73):

  proximity = close / max(high over the last `lookback` daily bars)
  * Long when proximity ≥ `proximity_floor` (default 0.97 — within 3% of
    the 52-week high) AND close > SMA-`trend_sma` (a confirmed uptrend, so
    we buy strength near a high, not a stalling name rolling over).

Timeframe = MULTI_DAY: reads DAILY bars + its own DAILY ATR. One entry
per symbol per day; exits ride a momentum-continuation bracket (a wider
reward target than stop) with a multi-week max-hold. LONG-ONLY. Enters
OBSERVING at $0 — it must earn conviction on the real-price shadow book
before it risks capital.

Gates:
  1. Regime      — skip RISK_OFF / CRASH (momentum breaks in a rout).
  2. Weekday/RTH — entries 09:45-15:30 ET, weekdays only.
  3. History     — need ≥ `lookback` daily bars for the 52-week high.
  4. Proximity+trend — the long predicate above.
  5. Daily ATR   — positive (sizing + stop).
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
from app.modules.strategies.rsi2_reversion import _daily_atr

log = structlog.get_logger("strategy.fifty_two_week_high")

ET = ZoneInfo("America/New_York")


# ───────────────────────── config ─────────────────────────


@dataclass(slots=True)
class FiftyTwoWeekHighConfig:
    lookback: int = 252             # ~1 trading year for the 52-week high
    proximity_floor: float = 0.97   # within 3% of the 52-week high
    trend_sma: int = 50             # uptrend confirmation
    atr_period: int = 14
    atr_stop_mult: float = 2.0      # protective stop
    reward_atr_mult: float = 4.0    # let a continuation run (asymmetric)
    max_hold_days: int = 20         # momentum needs multi-week room
    base_risk_per_trade_pct: float = 0.005
    max_spread_bps: float = 8.0
    emit_after_et: dtime = dtime(9, 45)
    emit_until_et: dtime = dtime(15, 30)
    regime_blacklist: tuple[str, ...] = ("RISK_OFF", "CRASH")
    # P.75 (C3) — a non-empty fallback universe so an absent constructor arg
    # doesn't silently self-block (the registry always passes the live
    # scan universe; this only matters for direct/test construction). Mirrors
    # IBSReversionStrategy's config.universe default; the three broadest,
    # most-liquid index ETFs carry a valid 52-week-high momentum signal.
    universe: tuple[str, ...] = ("SPY", "QQQ", "IWM")


# ───────────────────────── strategy ─────────────────────────


class FiftyTwoWeekHighStrategy(StrategyBase):
    id = "FIFTY_TWO_WEEK_HIGH"
    sleeve_pct = 0.06
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: FiftyTwoWeekHighConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or FiftyTwoWeekHighConfig()
        self.universe: list[str] = list(
            universe if universe is not None else self.config.universe
        )
        self._emitted_today: dict[str, date] = {}

    async def warmup(self, ctx: PlatformCtx) -> None:
        log.debug("fifty_two_week_high.warmup_daily_cache_only", symbols=len(self.universe))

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

            for sym in self.universe:
                t.scanned()
                if self._emitted_today.get(sym) == today:
                    t.skip(sym, "one_per_day", f"{sym} already traded today")
                    continue

                bars = ctx.market_data.daily_bars_cached(sym, cfg.lookback + 5)
                if len(bars) < cfg.lookback:
                    t.skip(
                        sym, "history",
                        f"{sym} only {len(bars)} daily bars (<{cfg.lookback})",
                    )
                    continue

                window = bars[-cfg.lookback:]
                high_52w = max(float(b.high) for b in window)
                closes = [float(b.close) for b in bars]
                close = closes[-1]
                if high_52w <= 0:
                    t.skip(sym, "no_signal", f"{sym} no valid 52-wk high")
                    continue
                proximity = close / high_52w
                sma = sum(closes[-cfg.trend_sma:]) / cfg.trend_sma

                if not (proximity >= cfg.proximity_floor and close > sma):
                    t.skip(
                        sym, "no_signal",
                        f"{sym} proximity {proximity:.3f} "
                        f"(need ≥{cfg.proximity_floor:.2f}) "
                        f"trend {'up' if close > sma else 'down'}",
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

                stop = close - cfg.atr_stop_mult * atr
                target = close + cfg.reward_atr_mult * atr
                if abs(close - stop) <= 0 or target <= close:
                    t.skip(sym, "degenerate", f"{sym} degenerate bracket")
                    continue

                self._emitted_today[sym] = today
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(
                    sym,
                    f"{sym} BUY — {proximity * 100:.1f}% of 52-wk high "
                    f"{high_52w:.2f}, uptrend (>{cfg.trend_sma}d SMA {sma:.2f})",
                )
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
                        f"52wkhigh BUY {sym} close={close:.2f} "
                        f"prox={proximity:.3f} high52w={high_52w:.2f} "
                        f"sma{cfg.trend_sma}={sma:.2f} atr={atr:.2f}"
                    ),
                    confidence=0.55,
                    proposed_at=ctx.now,
                    extra={
                        "proximity": proximity,
                        "high_52w": high_52w,
                        f"sma{cfg.trend_sma}": sma,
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
