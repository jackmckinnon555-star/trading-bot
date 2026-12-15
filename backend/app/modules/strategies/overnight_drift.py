"""OVERNIGHT_DRIFT — capture the close-to-open equity risk premium (P.60.E).

Buy a broad index ETF near the close, exit near the next open. Basis: the
"overnight return anomaly" — Cooper-Cliff-Gulen (2008); Lou-Polk-Skouras
(2019, JFE "A tug of war: Overnight versus intraday expected returns") —
essentially all of the equity premium has historically accrued OVERNIGHT,
intraday returns ~0. A pure time-bounded edge with near-ZERO correlation
to every intraday strategy: it holds only while everything else is flat,
so it's the single best diversifier in the P.60.E roster.

Universe = broad ETFs (SPY/QQQ/IWM) — the anomaly is an index-level
premium; single names add idiosyncratic gap risk. Long-only.

Risk controls (the documented failure mode is gap-downs in selloffs):
  * Skip `RISK_OFF` regime.
  * Skip the night before a known high-vol event (FOMC/CPI eve) via an
    injected `avoidance_check` (wired to CalendarSeasonality at registration).
  * A `crash_stop_pct` catastrophe stop caps the tail gap-down loss.

Backtest: this is the one strategy that does NOT use the generic bracket
bar-replay — it's a close[t]→open[t+1] hold, computed DIRECTLY from daily
OHLC (`overnight_returns`). The live exit is the orchestrator's next-open
max-hold flatten; the bracket here carries only the crash-stop + a far
target so the position survives to the next session.
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import date, datetime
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

log = structlog.get_logger("strategy.overnight_drift")

ET = ZoneInfo("America/New_York")


@dataclass(slots=True)
class OvernightDriftConfig:
    crash_stop_pct: float = 0.03          # catastrophe gap-down guard
    far_target_pct: float = 0.02          # nominal — real exit is next-open
    base_risk_per_trade_pct: float = 0.005
    max_hold_hours: int = 18              # close -> next-day open flatten
    emit_after_et: dtime = dtime(15, 45)  # near the close
    emit_until_et: dtime = dtime(15, 58)
    regime_blacklist: tuple[str, ...] = ("RISK_OFF", "CRASH")


class OvernightDriftStrategy(StrategyBase):
    id = "OVERNIGHT_DRIFT"
    sleeve_pct = 0.08
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: OvernightDriftConfig | None = None,
        avoidance_check: Callable[[datetime], object] | None = None,
    ) -> None:
        super().__init__()
        self.config = config or OvernightDriftConfig()
        self.universe: list[str] = list(universe or ["SPY", "QQQ", "IWM"])
        # Returns truthy when `now` is the eve of a high-vol event → skip.
        self._avoidance_check = avoidance_check
        self._emitted_today: dict[str, date] = {}

    async def warmup(self, ctx: PlatformCtx) -> None:
        if not self.universe:
            return
        try:
            await ctx.market_data.update_subscriptions(self.universe)
        except Exception as e:
            log.warning("overnight.warmup_subscribe_err", err=str(e))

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
                t.block(f"regime {ctx.regime} blacklisted (gap-down risk)")
                return
            now_et = ctx.now.astimezone(ET)
            if now_et.weekday() >= 5:
                t.block("weekend — no session")
                return
            if not (cfg.emit_after_et <= now_et.time() <= cfg.emit_until_et):
                t.block(
                    f"outside close window {cfg.emit_after_et.strftime('%H:%M')}-"
                    f"{cfg.emit_until_et.strftime('%H:%M')} ET"
                )
                return
            if self._avoidance_check is not None:
                try:
                    if self._avoidance_check(ctx.now):
                        t.block("eve of a high-vol event (FOMC/CPI) — skip overnight")
                        return
                except Exception:
                    pass
            today = now_et.date()

            for sym in self.universe:
                t.scanned()
                if self._emitted_today.get(sym) == today:
                    t.skip(sym, "one_per_day", f"{sym} already held tonight")
                    continue
                if ctx.open_positions and sym in ctx.open_positions:
                    t.skip(sym, "open", f"{sym} position already open")
                    continue
                bar = ctx.market_data.last_bar(sym)
                if bar is None or float(bar.close) <= 0:
                    t.skip(sym, "price", f"{sym} no price")
                    continue
                close = float(bar.close)
                stop = close * (1.0 - cfg.crash_stop_pct)
                target = close * (1.0 + cfg.far_target_pct)

                self._emitted_today[sym] = today
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(sym, f"{sym} BUY overnight @ {close:.2f} (exit next open)")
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
                        max_hold_seconds=cfg.max_hold_hours * 3600,
                        stop_limit_offset_bps=50.0,
                    ),
                    rationale=(
                        f"overnight {sym} close={close:.2f} "
                        f"crash_stop={cfg.crash_stop_pct:.0%}"
                    ),
                    confidence=0.58,
                    proposed_at=ctx.now,
                    extra={"overnight": True, "regime_at_entry": ctx.regime},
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


# ─────────────────────────── direct close→open backtest ───────────────────────────


def overnight_returns(daily_bars, *, crash_stop_pct: float = 0.03) -> list[float]:
    """Per-night fractional returns of the close[t]→open[t+1] hold, with a
    catastrophe stop: if the next open gapped below the crash stop, the
    night's return is floored at -crash_stop_pct (the protective exit).

    This is the HONEST backtest for OVERNIGHT_DRIFT — the bracket bar-replay
    can't model a next-open exit. Feed the resulting return series into the
    Sharpe machinery (annualize over ~252 nights)."""
    bars = sorted(daily_bars, key=lambda b: b.ts)
    out: list[float] = []
    for i in range(len(bars) - 1):
        c = float(bars[i].close)
        o = float(bars[i + 1].open)
        if c <= 0:
            continue
        ret = (o - c) / c
        out.append(max(ret, -crash_stop_pct))
    return out
