"""WEEKLY_INDEX_REVERSION_BT — R-001 of the P.84 weekly research cadence.
P.95 research round. **BACKTEST-ONLY.**

Pre-registered in `docs/RESEARCH_LOG.md` on 2026-07-21, BEFORE any run.
The constants below ARE that registration; they were never adjusted after
seeing a result. Verbatim spec:

    Universe: SPY, QQQ.
    Entry: BUY at the close of any week whose Friday close is below the
      prior Friday close for 2 consecutive weeks AND the close remains
      above the 40-week SMA (uptrend filter — mean-reversion, not
      falling-knife catching). One position per symbol.
    Exit: close of the 5th trading day after entry (time exit), OR the
      catastrophe stop.
    Bracket: stop = entry - 2.5 x daily ATR(14); target = entry +
      5 x ATR (time exit dominates by design).
    Expected turnover: ~8-14 round-trips/year/symbol.
    Harness: daily replay, 10-year window, per-symbol calibrated costs.

SPEC READINGS CHOSEN (recorded in the log; each is the conservative
reading — fewer trades, never the flattering one):

  R1. "Friday close" -> the weekly series is the ISO-week LAST close
      (`weekly_bars.to_weekly`), and an entry may fire ONLY on a session
      that is actually a Friday with a bar for that symbol. A week whose
      Friday is a market holiday therefore contributes to the history but
      can never produce an entry. Fewer trades than treating the
      Thursday close as "the Friday".
  R2. "below the prior Friday close for 2 consecutive weeks" -> BOTH of
      the last two weekly changes must be negative
      (close[-1] < close[-2] AND close[-2] < close[-3]) — i.e. two
      consecutive DOWN weeks, not merely "this week is below the close
      of two weeks ago". The stricter of the two readings.
  R3. "40-week SMA" -> the simple mean of the trailing 40 WEEKLY closes
      INCLUDING the current one, and the filter is strict (`>`), so a
      close exactly on the SMA does not qualify.
  R4. "close of the 5th trading day after entry" -> the replay engine
      counts `max_hold_seconds // 86400` in TRADING days and begins
      counting on the session AFTER the entry bar, so
      `max_hold_seconds = 5 * 86400` exits at the close of the 5th
      trading session after entry — exactly as registered.

Timeframe = MULTI_DAY: reads DAILY bars (`daily_bars_cached`) and its own
daily ATR. It is deliberately NOT registered in `registry._build_suite`,
and its runtime id carries a `_BT` suffix distinct from every live
strategy id so its backtest can never join to (or pollute) any live
strategy's track record. Adoption requires `EDGE_DETECTED` under the
unchanged honesty gates; any other outcome changes nothing.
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
from app.modules.strategies.weekly_bars import weekly_closes

log = structlog.get_logger("strategy.weekly_index_reversion")

ET = ZoneInfo("America/New_York")

FRIDAY = 4


# ───────────────────────── pure signal math ─────────────────────────


def consecutive_down_weeks(closes: list[float], n: int) -> bool:
    """True when the last ``n`` weekly changes are ALL negative.

    ``closes`` is chronological weekly closes with the current week last.
    Reading R2: two consecutive DOWN weeks, not "below the close of two
    weeks ago".
    """
    if n <= 0 or len(closes) < n + 1:
        return False
    return all(closes[-k] < closes[-k - 1] for k in range(1, n + 1))


def above_weekly_sma(closes: list[float], period: int) -> bool:
    """True when the latest weekly close is strictly above the simple mean
    of the trailing ``period`` weekly closes (current week included)."""
    if period <= 0 or len(closes) < period:
        return False
    window = closes[-period:]
    return closes[-1] > sum(window) / len(window)


def weekly_reversion_signal(
    closes: list[float], *, down_weeks: int = 2, sma_weeks: int = 40
) -> bool:
    """The full pre-registered R-001 entry predicate."""
    return consecutive_down_weeks(closes, down_weeks) and above_weekly_sma(
        closes, sma_weeks
    )


# ───────────────────────── config ─────────────────────────


@dataclass(slots=True)
class WeeklyIndexReversionConfig:
    down_weeks: int = 2              # consecutive down weeks required
    sma_weeks: int = 40              # 40-week trend filter
    hold_days: int = 5               # close of the 5th trading day after entry
    atr_period: int = 14             # DAILY ATR
    atr_stop_mult: float = 2.5       # registered catastrophe stop
    atr_target_mult: float = 5.0     # registered far target (time exit rules)
    base_risk_per_trade_pct: float = 0.005
    max_spread_bps: float = 6.0      # liquid index ETFs (no-op in replay)
    emit_after_et: dtime = dtime(10, 0)
    emit_until_et: dtime = dtime(15, 55)
    regime_blacklist: tuple[str, ...] = ("CRASH",)
    universe: tuple[str, ...] = ("SPY", "QQQ")


# ───────────────────────── strategy ─────────────────────────


class WeeklyIndexReversionStrategy(StrategyBase):
    id = "WEEKLY_INDEX_REVERSION_BT"
    sleeve_pct = 0.06
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: WeeklyIndexReversionConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or WeeklyIndexReversionConfig()
        self.universe: list[str] = list(
            universe if universe is not None else self.config.universe
        )

    async def warmup(self, ctx: PlatformCtx) -> None:
        log.debug("weekly_rev.warmup", symbols=len(self.universe))

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        # Backtest-only: no live tuning surface.
        return None

    def _daily_bars_needed(self) -> int:
        cfg = self.config
        # (40 weekly closes + down_weeks lookback) weeks of daily bars,
        # plus a generous cushion for holiday-shortened weeks.
        weeks = cfg.sma_weeks + cfg.down_weeks + 2
        return max(weeks * 5 + 20, cfg.atr_period + 5)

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
                t.block(f"regime {ctx.regime} blacklisted")
                return

            now_et = ctx.now.astimezone(ET)
            today = now_et.date()
            if today.weekday() != FRIDAY:
                t.block("not a Friday — R-001 trades the weekly close only")
                return
            if not (cfg.emit_after_et <= now_et.time() <= cfg.emit_until_et):
                t.block(
                    f"outside entry window {cfg.emit_after_et.strftime('%H:%M')}-"
                    f"{cfg.emit_until_et.strftime('%H:%M')} ET"
                )
                return

            need = self._daily_bars_needed()
            for sym in self.universe:
                t.scanned()
                if sym in (getattr(ctx, "open_positions", None) or {}):
                    t.skip(sym, "already_open", f"{sym} already held")
                    continue

                bars = ctx.market_data.daily_bars_cached(sym, need)
                if len(bars) < cfg.atr_period + 1:
                    t.skip(
                        sym, "history",
                        f"{sym} only {len(bars)} daily bars "
                        f"(<{cfg.atr_period + 1})",
                    )
                    continue
                # Reading R1 — the signal is a Friday-CLOSE signal, so the
                # symbol must actually have printed a bar today.
                if bars[-1].ts.date() != today:
                    t.skip(sym, "stale_bar", f"{sym} no bar for {today}")
                    continue

                wcloses = weekly_closes(bars)
                if len(wcloses) < cfg.sma_weeks:
                    t.skip(
                        sym, "history",
                        f"{sym} only {len(wcloses)} weekly closes "
                        f"(<{cfg.sma_weeks})",
                    )
                    continue
                if not weekly_reversion_signal(
                    wcloses, down_weeks=cfg.down_weeks, sma_weeks=cfg.sma_weeks
                ):
                    t.skip(
                        sym, "no_signal",
                        f"{sym} not {cfg.down_weeks} down weeks above the "
                        f"{cfg.sma_weeks}w SMA",
                    )
                    continue

                close = float(bars[-1].close)
                atr = _daily_atr(bars, cfg.atr_period)
                if atr is None or atr <= 0 or close <= 0:
                    t.skip(sym, "atr", f"{sym} no usable daily ATR")
                    continue

                spread_bps = self._median_spread_bps(sym, ctx)
                if spread_bps is not None and spread_bps > cfg.max_spread_bps:
                    t.skip(
                        sym, "spread",
                        f"{sym} spread {spread_bps:.1f}bps > "
                        f"{cfg.max_spread_bps:.0f}",
                    )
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
                    f"{sym} BUY — {cfg.down_weeks} down weeks, close above "
                    f"the {cfg.sma_weeks}w SMA, {cfg.hold_days}d time exit",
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
                        f"weeklyrev BUY {sym} close={close:.2f} "
                        f"atr={atr:.2f} stop={stop:.2f} target={target:.2f} "
                        f"downweeks={cfg.down_weeks} sma={cfg.sma_weeks}w"
                    ),
                    confidence=0.55,
                    proposed_at=ctx.now,
                    extra={
                        "daily_atr": atr,
                        "weekly_closes_seen": len(wcloses),
                        "entry_day": today.isoformat(),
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
