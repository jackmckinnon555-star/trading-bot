"""TURN_OF_MONTH — the turn-of-month equity effect on index ETFs
(P.81 / p47.4 new angle).

Buys a broad-index ETF into the last few sessions of the calendar month and
holds through the first sessions of the new month. The turn-of-month (TOM)
effect — equity returns concentrate disproportionately in the days
surrounding the month boundary — is one of the most persistent documented
calendar anomalies (Lakonishok & Smidt 1988, "Are Seasonal Anomalies Real?";
McConnell & Xu 2008, "Equity Returns at the Turn of the Month"), usually
attributed to month-end institutional flows (pension contributions, payroll
401(k) sweeps, fund rebalancing).

Why this angle for THIS stack: every prior daily addition (IBS, RSI2,
OVERNIGHT, ETF rotation, 52wk-high) failed its honest backtest primarily on
COST DRAG — per-trade edges of a few bps shredded by round-trip friction.
TOM trades ONCE per month per symbol on the most liquid ETFs in existence,
so cost drag is near-irrelevant by construction. That makes it the best
a-priori candidate available to a keyless daily-OHLC stack. It still must
prove itself: the pre-registered replay verdict is recorded whatever it
says, and the conviction gate governs capital as for every strategy.

PRE-REGISTERED SPEC (fixed BEFORE the first backtest run; the constants
below ARE the registration — never adjusted after seeing results):
  * Universe: SPY + QQQ (already in the daily cache).
  * Entry: LONG during any of the last 4 WEEKDAYS of the calendar month
    (first qualifying session wins; at most ONE entry per symbol per
    month). Weekday-based month math — a market holiday inside the window
    simply shifts entry to the next qualifying session; a holiday-eaten
    window skips the month.
  * Exit: time-based, ``max_hold_seconds = 7 * 86400``. Semantics differ
    by engine and BOTH are part of the registration:
      - REPLAY (the verdict instrument): the daily engine counts the
        value in TRADING days and exits at the close of the 7th session
        AFTER the entry session → a T-4 entry exits at the close of the
        new month's 4th session (T+4). The classic Lakonishok/McConnell
        window (T-1..T+3) is fully contained in the hold; the one extra
        tail session is part of what the recorded verdict measured.
      - LIVE: the orchestrator max-hold is wall-clock → 7 calendar days
        ≈ 5 trading sessions, so a T-4 entry exits ≈ T+1. The live hold
        is SHORTER than the replay window, trimming the tail sessions
        where the documented effect is weakest — conservative, never
        edge-inflating.
  * Risk: catastrophe stop at entry − 3.0 × daily ATR(14) (the trade is a
    time-window hold, not a level play — the stop is disaster insurance);
    far target at entry + 6.0 × ATR (the time exit dominates).
  * Regime: skip CRASH only (an unconditional calendar long has no
    business buying into a rout); no other filters.

Timeframe = MULTI_DAY: reads DAILY bars (`daily_bars_cached`) + its own
daily ATR; never subscribes to the intraday WS (daily-cache-only, like
IBS/RSI2 — keeps the WS set under the Alpaca-free cap).

Lifecycle (P.81 review fixes):
  * The one-per-month budget is NOT burned when the symbol is already held
    by another strategy (skip-without-mark; the budget survives to the
    next qualifying session) and it SURVIVES restarts via the P.62
    `_persist_last_rebalance` engine-state helpers (strategy-level month
    key — a mid-window restart after one symbol entered conservatively
    stands the whole strategy down for the rest of that month).
  * Accepted residuals (documented, not defects to fix here): a proposal
    dropped by the orchestrator's same-tick same-symbol confidence dedupe
    still burns the month (rare — needs a competing same-tick proposal on
    SPY/QQQ); live bracket stop legs are day-TIF so after day 1 the
    wall-clock max-hold is the only automatic exit (roster-wide platform
    behavior — the replay's every-bar stop makes the verdict instrument
    MORE protected than live, i.e. conservative for the anomaly, and the
    market-holiday edge (stale-bar emission into a closed session) is
    bounded by the broker rejecting/queueing the day order.
"""
from __future__ import annotations

import calendar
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

log = structlog.get_logger("strategy.turn_of_month")

ET = ZoneInfo("America/New_York")


# ───────────────────────── pure date math ─────────────────────────


def month_weekdays(year: int, month: int) -> list[date]:
    """All weekdays (Mon-Fri) of the given calendar month, ascending."""
    _, n_days = calendar.monthrange(year, month)
    return [
        d
        for day in range(1, n_days + 1)
        if (d := date(year, month, day)).weekday() < 5
    ]


def is_tom_entry_day(d: date, *, window: int = 4) -> bool:
    """True when ``d`` is one of the last ``window`` weekdays of its month
    (the pre-registered turn-of-month entry window)."""
    if d.weekday() >= 5:
        return False
    return d in month_weekdays(d.year, d.month)[-window:]


# ───────────────────────── config ─────────────────────────


@dataclass(slots=True)
class TurnOfMonthConfig:
    entry_window_weekdays: int = 4   # last N weekdays of the month
    hold_days: int = 7               # see the max-hold semantics note above
    atr_period: int = 14
    atr_stop_mult: float = 3.0       # catastrophe stop — wide by design
    atr_target_mult: float = 6.0     # far target; the time exit dominates
    base_risk_per_trade_pct: float = 0.005
    max_spread_bps: float = 6.0      # liquid index ETFs
    emit_after_et: dtime = dtime(10, 0)
    emit_until_et: dtime = dtime(15, 55)
    regime_blacklist: tuple[str, ...] = ("CRASH",)
    universe: tuple[str, ...] = ("SPY", "QQQ")


# ───────────────────────── strategy ─────────────────────────


class TurnOfMonthStrategy(StrategyBase):
    id = "TURN_OF_MONTH"
    sleeve_pct = 0.08
    timeframe = "MULTI_DAY"
    requires = ["alpaca"]
    requires_hitl: bool = False
    hitl_window_seconds: int = 900

    def __init__(
        self,
        *,
        universe: list[str] | None = None,
        config: TurnOfMonthConfig | None = None,
    ) -> None:
        super().__init__()
        self.config = config or TurnOfMonthConfig()
        self.universe: list[str] = list(
            universe if universe is not None else self.config.universe
        )
        # One entry per symbol per calendar month.
        self._emitted_month: dict[str, tuple[int, int]] = {}
        # Strategy-level month already persisted to engine_state (avoids a
        # redundant write per tick once the month is recorded).
        self._persisted_month: tuple[int, int] | None = None

    async def warmup(self, ctx: PlatformCtx) -> None:
        # Daily-cache-only (no WS subscription — same posture as IBS/RSI2).
        # P.81 review F2 — restart safety via the P.62 engine-state helpers:
        # if this month's entry was already made before a restart /
        # soft_restart rebuilt the instance, stand the WHOLE strategy down
        # for the rest of the month (conservative: a mid-window restart
        # after only one symbol entered also stands the other down).
        persisted = await self._load_last_rebalance(ctx)
        if persisted is not None:
            now_month = ctx.now.astimezone(ET).date()
            if persisted == (now_month.year, now_month.month):
                self._persisted_month = persisted
                for sym in self.universe:
                    self._emitted_month[sym] = persisted
        log.debug("tom.warmup_daily_cache_only", symbols=len(self.universe))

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
                t.block(f"regime {ctx.regime} blacklisted (no calendar longs in a rout)")
                return

            now_et = ctx.now.astimezone(ET)
            today = now_et.date()
            if today.weekday() >= 5:
                t.block("weekend — no RTH session")
                return
            if not (cfg.emit_after_et <= now_et.time() <= cfg.emit_until_et):
                t.block(
                    f"outside entry window {cfg.emit_after_et.strftime('%H:%M')}-"
                    f"{cfg.emit_until_et.strftime('%H:%M')} ET"
                )
                return
            if not is_tom_entry_day(today, window=cfg.entry_window_weekdays):
                t.block(
                    f"not a turn-of-month day (last {cfg.entry_window_weekdays} "
                    f"weekdays of the month)"
                )
                return
            month_key = (today.year, today.month)

            for sym in self.universe:
                t.scanned()
                if self._emitted_month.get(sym) == month_key:
                    t.skip(sym, "one_per_month", f"{sym} already entered this month")
                    continue
                # P.81 review F1 — another strategy already holds this symbol
                # (the orchestrator's book-wide open-symbol guard would drop
                # the proposal anyway): skip WITHOUT burning the monthly
                # budget so a later qualifying session can still enter.
                if sym in (getattr(ctx, "open_positions", None) or {}):
                    t.skip(
                        sym, "already_open",
                        f"{sym} already held on the book — budget preserved",
                    )
                    continue

                bars = ctx.market_data.daily_bars_cached(sym, cfg.atr_period + 5)
                if len(bars) < cfg.atr_period + 1:
                    t.skip(
                        sym, "history",
                        f"{sym} only {len(bars)} daily bars "
                        f"(<{cfg.atr_period + 1})",
                    )
                    continue

                close = float(bars[-1].close)
                if close <= 0:
                    t.skip(sym, "price", f"{sym} degenerate close")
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
                target = close + cfg.atr_target_mult * atr
                if stop <= 0 or stop >= close or target <= close:
                    t.skip(sym, "degenerate", f"{sym} degenerate bracket")
                    continue

                self._emitted_month[sym] = month_key
                # P.81 review F2 — persist the strategy-level month so a
                # restart can't produce a second same-month entry (no-op
                # without an engine_state repo, e.g. in the replay).
                if self._persisted_month != month_key:
                    await self._persist_last_rebalance(ctx, month_key)
                    self._persisted_month = month_key
                self.last_emit_at = ctx.now
                self.n_emitted += 1
                t.emit(
                    sym,
                    f"{sym} BUY — turn-of-month window (last "
                    f"{cfg.entry_window_weekdays} weekdays), hold "
                    f"~{cfg.hold_days}d into the new month",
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
                        max_hold_seconds=cfg.hold_days * 86400,
                        stop_limit_offset_bps=50.0,
                    ),
                    rationale=(
                        f"tom BUY {sym} close={close:.2f} atr={atr:.2f} "
                        f"stop={stop:.2f} target={target:.2f} "
                        f"window=last{cfg.entry_window_weekdays}wd"
                    ),
                    confidence=0.55,
                    proposed_at=ctx.now,
                    extra={
                        "daily_atr": atr,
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
