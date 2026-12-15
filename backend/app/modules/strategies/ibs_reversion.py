"""IBS_REVERSION — Internal Bar Strength daily mean-reversion on index ETFs
(P.73.E / p46.0 new angle).

A single-bar mean-reversion signal distinct from everything else in the
roster: it buys a broad-index ETF that CLOSED near the LOW of its daily
range (a weak, "sold-into-the-close" day) in the expectation of a bounce
over the next 1-2 sessions. Where RSI2 needs a 200-day trend + a 2-period
oscillator, IBS needs only today's OHLC — a different, faster-firing edge.

  IBS = (close - low) / (high - low)   ∈ [0, 1]
  * Long when IBS < `ibs_buy_below` (default 0.20 — closed in the bottom
    fifth of the day's range). Exit rides a wide-stop / modest-target
    bracket with a short max-hold (the bounce is a 1-2 day phenomenon).

Empirical basis: the IBS effect is a well-documented equity-index
anomaly (see e.g. Pagolu/Kakani; QuantitativeTrading blog studies on
SPY/QQQ) — a low close-within-range is followed by positive next-day
returns on liquid index ETFs, a liquidity-provision premium rather than
a forecasting edge. LONG-ONLY on index ETFs (the symmetric high-IBS
short is structurally unpaid — same equity-drift asymmetry as RSI2's
short leg).

Timeframe = MULTI_DAY: reads DAILY bars (`daily_bars_cached`) and its own
DAILY ATR (the live MarketData.atr() is 5-min-scale). One entry per
symbol per day; exits ride the bracket. Enters OBSERVING at $0 — it must
earn conviction on the real-price shadow book before it risks capital.

Gates:
  1. Regime      — skip RISK_OFF / CRASH (mean-reversion breaks in a rout).
  2. Weekday/RTH — entries 09:45-15:30 ET, weekdays only.
  3. History     — need ≥ `atr_period` + 1 daily bars for ATR.
  4. Range       — the bar must have a non-degenerate high>low range.
  5. IBS         — the long predicate above.
  6. Daily ATR   — positive (sizing + stop).
  7. Spread      — skip names over `max_spread_bps` (no-op in backtest).
  8. One-per-day — at most one entry per symbol per session.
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

log = structlog.get_logger("strategy.ibs_reversion")

ET = ZoneInfo("America/New_York")


# ───────────────────────── config ─────────────────────────


@dataclass(slots=True)
class IBSReversionConfig:
    ibs_buy_below: float = 0.20     # closed in the bottom fifth of the range
    atr_period: int = 14
    atr_stop_mult: float = 2.5      # wide — a bounce needs room, not a scalp
    target_atr_mult: float = 1.0    # modest mean-reversion target
    max_hold_days: int = 2          # the IBS bounce is a 1-2 day phenomenon
    base_risk_per_trade_pct: float = 0.005
    max_spread_bps: float = 6.0     # liquid index ETFs
    emit_after_et: dtime = dtime(9, 45)
    emit_until_et: dtime = dtime(15, 30)
    regime_blacklist: tuple[str, ...] = ("RISK_OFF", "CRASH")
    # Default universe = the three most-liquid broad-index ETFs (the IBS
    # effect is documented on index ETFs, not single names).
    universe: tuple[str, ...] = ("SPY", "QQQ", "IWM")


# ───────────────────────── strategy ─────────────────────────


class IBSReversionStrategy(StrategyBase):
    id = "IBS_REVERSION"
    sleeve_pct = 0.06
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: IBSReversionConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or IBSReversionConfig()
        self.universe: list[str] = list(
            universe if universe is not None else self.config.universe
        )
        self._emitted_today: dict[str, date] = {}

    async def warmup(self, ctx: PlatformCtx) -> None:
        # Daily-cache-only: reads daily_bars_cached, never the intraday WS
        # (keeps the WS subscription under the ~30-symbol Alpaca-free cap).
        log.debug("ibs.warmup_daily_cache_only", symbols=len(self.universe))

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

                bars = ctx.market_data.daily_bars_cached(sym, cfg.atr_period + 5)
                if len(bars) < cfg.atr_period + 1:
                    t.skip(
                        sym, "history",
                        f"{sym} only {len(bars)} daily bars "
                        f"(<{cfg.atr_period + 1})",
                    )
                    continue

                last = bars[-1]
                high, low, close = float(last.high), float(last.low), float(last.close)
                rng = high - low
                if rng <= 0:
                    t.skip(sym, "range", f"{sym} degenerate (high==low)")
                    continue

                ibs = (close - low) / rng
                if ibs >= cfg.ibs_buy_below:
                    t.skip(
                        sym, "no_signal",
                        f"{sym} IBS {ibs:.2f} >= {cfg.ibs_buy_below:.2f} "
                        f"(not sold into the close)",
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
                target = close + cfg.target_atr_mult * atr
                if abs(close - stop) <= 0 or target <= close:
                    t.skip(sym, "degenerate", f"{sym} degenerate bracket")
                    continue

                self._emitted_today[sym] = today
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(
                    sym,
                    f"{sym} BUY — IBS {ibs:.2f} (sold into the close), "
                    f"target +{cfg.target_atr_mult:.1f} ATR {target:.2f}",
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
                        f"ibs BUY {sym} close={close:.2f} ibs={ibs:.2f} "
                        f"atr={atr:.2f} stop={stop:.2f} target={target:.2f}"
                    ),
                    confidence=0.55,
                    proposed_at=ctx.now,
                    extra={
                        "ibs": ibs,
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


# ───────────────────────── pure indicator ─────────────────────────


def compute_ibs(high: float, low: float, close: float) -> float | None:
    """Internal Bar Strength = (close - low) / (high - low). None on a
    degenerate (high==low) bar."""
    rng = high - low
    if rng <= 0:
        return None
    return (close - low) / rng
