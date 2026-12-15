"""TSMOM_ETF_BT — R-005 of the standing research cadence (P.97 Round 2).
**BACKTEST-ONLY.**

Pre-registered in `docs/RESEARCH_LOG.md` on 2026-09-01, BEFORE any run.
The constants below ARE that registration; they were never adjusted
after seeing a result. Verbatim spec:

    Economic rationale: time-series momentum (Moskowitz, Ooi &
      Pedersen, JFE 2012; Hurst, Ooi & Pedersen 2017) — the sign of an
      instrument's trailing 12-month return predicts its next-month
      return; among the largest, most replicated effects in the
      cross-asset literature.
    Universe: SPY, QQQ, IWM, DIA, EFA, TLT (the daily-cache ETF set;
      no new data source). Long-or-flat per instrument (the short half
      is out of scope by platform posture — stated honestly, this
      halves the published effect's expression).
    Entry: first trading day of each month, per ETF independently:
      12-1 momentum r = close[-22]/close[-253] - 1 on the daily-close
      series through and INCLUDING the entry session's close (the
      entry bar's own close is knowable at entry — the standard
      no-look-ahead TSMOM formulation; the P.97 post-ship audit
      reconciled this wording with the harness). r > 0 and not
      held -> BUY.
    Exit: 21-trading-day time exit (monthly position replacement —
      the churn reading; a persistent trend pays a full round-trip
      every month, the higher-cost reading, per R-002's R4 precedent).
    Bracket: catastrophe stop entry - 3 x daily ATR(14); target
      entry + 20 x ATR (non-binding placeholder, R-002's R5 precedent).

CONSERVATIVE READINGS (recorded in the log before the run):
  R1. The 12-1 window reads closes through and INCLUDING the entry
      session's close (the entry bar's close is known at the close that
      trades it; no FUTURE bar contributes). Names with fewer than 253
      closes are excluded from the check.
  R2. The monthly budget is consumed by the first session of a new
      calendar month whether or not the check succeeds (R-002 R3).
  R3. No vol scaling, no cross-sectional rank — the pure
      per-instrument sign rule as published.

Timeframe = MULTI_DAY: reads DAILY bars + its own daily ATR.
Deliberately NOT registered in `registry._build_suite`; the runtime id
carries a `_BT` suffix distinct from every live strategy id so its
backtest can never join to (or pollute) a live track record.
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

log = structlog.get_logger("strategy.tsmom_etf")

ET = ZoneInfo("America/New_York")

# The registered ETF set (all already in the daily cache).
_TSMOM_UNIVERSE = ["SPY", "QQQ", "IWM", "DIA", "EFA", "TLT"]


def tsmom_12_1(closes: list[float]) -> float | None:
    """The registered 12-1 momentum: `close[-22]/close[-253] - 1` on a
    chronological close series ending at the ENTRY session's close (R1 —
    the standard no-look-ahead formulation; reconciled by the P.97
    post-ship audit).

    Returns None when fewer than 253 closes exist (the name is excluded
    from the check rather than measured on a short window) or the base
    close is non-positive.
    """
    if len(closes) < 253:
        return None
    base = closes[-253]
    recent = closes[-22]
    if base <= 0:
        return None
    return recent / base - 1.0


@dataclass(slots=True)
class TsmomEtfConfig:
    hold_days: int = 21              # monthly position replacement
    atr_period: int = 14
    atr_stop_mult: float = 3.0       # registered catastrophe stop
    atr_target_mult: float = 20.0    # non-binding placeholder (R-002 R5)
    base_risk_per_trade_pct: float = 0.005
    emit_after_et: dtime = dtime(10, 0)
    emit_until_et: dtime = dtime(15, 55)


class TsmomEtfStrategy(StrategyBase):
    id = "TSMOM_ETF_BT"
    sleeve_pct = 0.06
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: TsmomEtfConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or TsmomEtfConfig()
        self.universe: list[str] = list(universe or _TSMOM_UNIVERSE)
        self._emitted_month: str | None = None

    async def warmup(self, ctx: PlatformCtx) -> None:
        log.debug("tsmom.warmup", symbols=len(self.universe))

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        # Backtest-only: no live tuning surface.
        return None

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        cfg = self.config
        t = self.begin_tick_thoughts()
        try:
            if not self.universe:
                t.block("universe empty")
                return
            now_et = ctx.now.astimezone(ET)
            if not (cfg.emit_after_et <= now_et.time() <= cfg.emit_until_et):
                t.block("outside the rebalance window")
                return
            month_key = now_et.strftime("%Y-%m")
            if self._emitted_month == month_key:
                t.block(f"{month_key} check already done")
                return
            # R2 — the first session of the month consumes the budget
            # whether or not the check succeeds.
            self._emitted_month = month_key

            held: set[str] = set(getattr(ctx, "open_positions", None) or {})
            for sym in self.universe:
                t.scanned()
                if sym in held:
                    t.skip(sym, "held", f"{sym} already held")
                    continue
                bars = ctx.market_data.daily_bars_cached(sym, 260)
                closes = [float(b.close) for b in bars]
                mom = tsmom_12_1(closes)
                if mom is None:
                    t.skip(
                        sym, "history",
                        f"{sym} only {len(closes)} daily closes (<253)",
                    )
                    continue
                if mom <= 0:
                    t.skip(sym, "trend", f"{sym} 12-1 momentum {mom:+.2%} ≤ 0")
                    continue
                atr = _daily_atr(bars, cfg.atr_period)
                close = closes[-1]
                if atr is None or atr <= 0 or close <= 0:
                    t.skip(sym, "atr", f"{sym} no usable daily ATR")
                    continue
                stop = close - cfg.atr_stop_mult * atr
                target = close + cfg.atr_target_mult * atr
                if stop <= 0 or stop >= close or target <= close:
                    t.skip(sym, "degenerate", f"{sym} degenerate bracket")
                    continue
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(
                    sym,
                    f"{sym} BUY — 12-1 momentum {mom:+.2%} > 0, hold to "
                    f"the next monthly check",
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
                        max_hold_seconds=cfg.hold_days * 86400,
                        stop_limit_offset_bps=50.0,
                    ),
                    rationale=(
                        f"tsmom BUY {sym} close={close:.2f} "
                        f"mom_12_1={mom:+.4f} atr={atr:.2f} stop={stop:.2f}"
                    ),
                    confidence=0.55,
                    proposed_at=ctx.now,
                    extra={
                        "mom_12_1": mom,
                        "daily_atr": atr,
                        "rebalance_month": month_key,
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
