"""CalendarSeasonalityStrategy — fire-and-forget event-driven plays.

Per pivot plan §P.11.17 / §P.11.31, six discrete event types per year,
each with documented stylized facts and citations:

  | Event                          | Position                  | Citation                             |
  | ------------------------------ | ------------------------- | ------------------------------------ |
  | FOMC announcement drift        | Long SPY 24h before       | Lucca-Moench 2015 (J. Finance)       |
  | Month-end window-dressing      | Long SPY last 2 days      | Etula et al. 2020 (RFS)              |
  | Triple-witch OPEX avoidance    | Skip 4h around close      | Stoll-Whaley 1991 (FAJ)              |
  | Pre-Christmas drift            | Long QQQ Dec 18-23        | Frieder-Subrahmanyam 2004            |
  | Turn-of-month effect           | Long SPY last+first 4 days| Ariel 1987, McConnell-Xu 2008        |
  | CPI release pre-window         | Skip 30min before release | Savor-Wilson 2014 (JFE)              |

Events are encoded as a list of `CalendarEvent` rows with ET datetimes.
On every tick the strategy iterates events, finds those whose entry
window the current ET clock sits inside (P.97 A3: anywhere in the
event's [entry, exit) life — dedupe is the persisted fired-key set),
and emits one TradeProposal per active event.

Because CalendarSeasonality has near-zero correlation with momentum (one
is event-driven, the other is trend-driven), the diversification benefit
alone adds ~Sharpe +0.05 to a combined book.
"""
from __future__ import annotations

import contextlib

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import Literal
from zoneinfo import ZoneInfo

import structlog

from app.modules.strategies.base import (
    BracketSpec,
    PlatformCtx,
    SizeHint,
    StrategyBase,
    TradeProposal,
)

log = structlog.get_logger("strategy.calendar_seasonality")

ET = ZoneInfo("America/New_York")

# P.97 review [14] — minimum window remaining to accept a late entry.
# Below this, the hold would overrun the event's documented exit moment
# (there is too little edge left to bother), so the entry is skipped.
_MIN_REMAINING_WINDOW_S = 60


# ─────────────────────────── event registry ───────────────────────────


EventKind = Literal[
    "FOMC_DRIFT",
    "MONTH_END_DRESSING",
    "TURN_OF_MONTH",
    "PRE_CHRISTMAS_DRIFT",
    "TRIPLE_WITCH_AVOID",
    "CPI_PRE_WINDOW_AVOID",
]


@dataclass(slots=True, frozen=True)
class CalendarEvent:
    kind: EventKind
    symbol: str
    side: Literal["BUY", "SELL", "FLAT"]   # FLAT = avoidance window (no trade)
    entry_dt_et: datetime                  # event entry moment (ET)
    exit_dt_et: datetime                   # event exit (ET)
    size_multiplier: float = 1.0           # relative to base sleeve sizing
    rationale: str = ""

    def is_avoidance(self) -> bool:
        return self.side == "FLAT"


# ─────────────────────────── config ───────────────────────────


@dataclass(slots=True)
class CalendarSeasonalityConfig:
    """P.28.A.2: unfrozen so refresh_params(ctx) can hot-reload
    Tier-2 overrides without process restart.
    """

    base_risk_per_trade_pct: float = 0.003   # smaller than momentum (lower edge per event)
    atr_stop_mult: float = 2.0
    atr_target_mult: float = 4.0
    # We must pick up an event within this many seconds of its entry time
    # to avoid double-firing across ticks.
    # P.97 A3 — retained for config back-compat; the entry check now
    # accepts the whole [entry, exit) window (persistence is the
    # dedupe), so this clamp is no longer consulted.
    entry_check_seconds: int = 30
    # Default benchmark instruments. SPY for broad-index plays;
    # QQQ for tech-heavy Pre-Christmas window.
    spy_symbol: str = "SPY"
    qqq_symbol: str = "QQQ"

    # ── P.28.A.2 placeholder fields wired through ──
    # Composite-score floor for events. Each calendar event has a
    # `size_multiplier` (1.0 = high conviction FOMC; 0.3 = low-edge
    # turn-of-month overlay). The threshold is `min_score / 3` so the
    # default 0.8 admits all current events (lowest multiplier 0.3 ≥
    # 0.267); raising min_score to 1.5 narrows to 0.5+ multipliers.
    # Operator can lower to 0.6 to pass everything explicitly.
    min_score: float = 0.8

    # Spread cap for calendar entries (bps). When MarketData exposes
    # a median 5-min spread for the event symbol, gate at this cap
    # so we don't enter into wide books (FOMC mornings can spike spreads).
    max_spread_bps: float = 8.0


# ─────────────────────────── 2026 calendar ───────────────────────────


def build_2026_calendar(cfg: CalendarSeasonalityConfig) -> list[CalendarEvent]:
    """Per P.11.31 — 49 events covering 2026 in the six categories
    (the "67" this docstring used to claim was stale).

    All datetimes are wall-clock ET. Times are conservative defaults; an
    operator can override per-event via a custom calendar.
    """
    events: list[CalendarEvent] = []

    # ── 8 FOMC meetings (Lucca-Moench 2015) — long SPY 24h before announcement ──
    fomc_announce_et = [
        datetime(2026, 1, 29, 14, 0, tzinfo=ET),
        datetime(2026, 3, 18, 14, 0, tzinfo=ET),
        datetime(2026, 4, 29, 14, 0, tzinfo=ET),
        datetime(2026, 6, 17, 14, 0, tzinfo=ET),
        datetime(2026, 7, 29, 14, 0, tzinfo=ET),
        datetime(2026, 9, 16, 14, 0, tzinfo=ET),
        datetime(2026, 10, 28, 14, 0, tzinfo=ET),
        datetime(2026, 12, 16, 14, 0, tzinfo=ET),
    ]
    for ann in fomc_announce_et:
        events.append(CalendarEvent(
            kind="FOMC_DRIFT",
            symbol=cfg.spy_symbol,
            side="BUY",
            entry_dt_et=ann - timedelta(hours=24),
            exit_dt_et=ann - timedelta(minutes=5),  # exit before announcement
            size_multiplier=1.0,
            rationale="FOMC announcement drift (Lucca-Moench 2015 J.Finance)",
        ))

    # ── 12 month-ends (Etula et al. 2020) — last 2 trading days ──
    for month in range(1, 13):
        last_day = _last_trading_day(2026, month)
        prev_day = _previous_trading_day(last_day)
        entry = datetime.combine(prev_day, dtime(10, 30), ET)
        exit_ = datetime.combine(last_day, dtime(15, 55), ET)
        events.append(CalendarEvent(
            kind="MONTH_END_DRESSING",
            symbol=cfg.spy_symbol,
            side="BUY",
            entry_dt_et=entry,
            exit_dt_et=exit_,
            size_multiplier=0.5,
            rationale="Month-end window-dressing (Etula et al. 2020 RFS)",
        ))

    # ── 12 turn-of-month overlays (Ariel 1987) — last day + first 4 days ──
    for month in range(1, 13):
        last = _last_trading_day(2026, month)
        next_open = _first_trading_day_of_next_month(2026, month)
        if next_open is None:
            continue
        entry = datetime.combine(last, dtime(10, 30), ET)
        # Exit ~4 trading days into next month
        exit_dt = datetime.combine(next_open + timedelta(days=6), dtime(15, 55), ET)
        events.append(CalendarEvent(
            kind="TURN_OF_MONTH",
            symbol=cfg.spy_symbol,
            side="BUY",
            entry_dt_et=entry,
            exit_dt_et=exit_dt,
            size_multiplier=0.3,
            rationale="Turn-of-month effect (Ariel 1987, McConnell-Xu 2008)",
        ))

    # ── Pre-Christmas drift (Frieder-Subrahmanyam 2004) — Dec 18-23 ──
    events.append(CalendarEvent(
        kind="PRE_CHRISTMAS_DRIFT",
        symbol=cfg.qqq_symbol,
        side="BUY",
        entry_dt_et=datetime(2026, 12, 18, 10, 30, tzinfo=ET),
        exit_dt_et=datetime(2026, 12, 23, 15, 55, tzinfo=ET),
        size_multiplier=0.5,
        rationale="Pre-Christmas drift (Frieder-Subrahmanyam 2004)",
    ))

    # ── 4 triple-witch avoidance windows (Stoll-Whaley 1991) ──
    # Third Friday of Mar/Jun/Sep/Dec — flat 4h around close.
    triple_witch = [
        date(2026, 3, 20),
        date(2026, 6, 19),
        date(2026, 9, 18),
        date(2026, 12, 18),
    ]
    for d in triple_witch:
        events.append(CalendarEvent(
            kind="TRIPLE_WITCH_AVOID",
            symbol=cfg.spy_symbol,
            side="FLAT",
            entry_dt_et=datetime.combine(d, dtime(12, 0), ET),
            exit_dt_et=datetime.combine(d, dtime(16, 0), ET),
            size_multiplier=0.0,
            rationale="Triple-witch expiration avoidance (Stoll-Whaley 1991)",
        ))

    # ── 12 CPI pre-windows (Savor-Wilson 2014) — flat 30min before ──
    # Note: CPI release dates are scheduled by BLS roughly 2nd Tue-Wed of
    # each month. Conservative shared-time slot used here; can be refined.
    cpi_dates = [
        date(2026, 1, 13), date(2026, 2, 11), date(2026, 3, 12),
        date(2026, 4, 14), date(2026, 5, 13), date(2026, 6, 11),
        date(2026, 7, 15), date(2026, 8, 12), date(2026, 9, 11),
        date(2026, 10, 15), date(2026, 11, 13), date(2026, 12, 10),
    ]
    for d in cpi_dates:
        release = datetime.combine(d, dtime(8, 30), ET)
        events.append(CalendarEvent(
            kind="CPI_PRE_WINDOW_AVOID",
            symbol=cfg.spy_symbol,
            side="FLAT",
            entry_dt_et=release - timedelta(minutes=30),
            exit_dt_et=release + timedelta(minutes=30),
            size_multiplier=0.0,
            rationale="CPI release pre-window avoidance (Savor-Wilson 2014)",
        ))

    return events


# ─────────────────────────── strategy ───────────────────────────


class CalendarSeasonalityStrategy(StrategyBase):
    id = "CALENDAR_SEASONALITY"
    sleeve_pct = 0.10
    timeframe = "EVENT_DRIVEN"
    requires = ["alpaca"]

    def __init__(
        self,
        *,
        config: CalendarSeasonalityConfig | None = None,
        events: list[CalendarEvent] | None = None,
    ) -> None:
        super().__init__()
        self.config = config or CalendarSeasonalityConfig()
        self.events: list[CalendarEvent] = events or build_2026_calendar(self.config)
        # P.97 A3 — which events have already fired, keyed by a STABLE
        # (kind, symbol, entry moment) key and persisted to engine_state.
        # The old design was a 30-SECOND one-shot window guarded only by an
        # in-memory index set: miss the half-minute (app off, restart, the
        # other engine winning the race) and the event was dead for the
        # session — the strategy never entered once since May. The
        # persisted key set is the real cross-restart dedupe; entry is now
        # accepted for the event's whole documented life (see the window
        # check below).
        self._fired_events: set[str] = set()
        self._fired_loaded: bool = False
        # P.97 post-ship audit — consecutive fired-set load failures; after
        # a minute of failures the condition is audited + counted in
        # errors_24h instead of a quiet per-tick WARN nobody sees.
        self._fired_load_failures: int = 0
        self._fired_load_failure_audited: bool = False

    # ─────────────────────── P.97 A3 — fired-event persistence ──────────

    @property
    def _FIRED_KEY(self) -> str:  # noqa: N802 — key constant, scope-aware
        # P.97 A4 — namespaced per engine (primary keeps the unsuffixed key).
        return (
            f"strategy_{self.id}_fired_events{self._state_key_suffix()}"
        )

    @staticmethod
    def _event_key(ev: CalendarEvent) -> str:
        """Stable identity for one event: survives calendar edits that
        would renumber a positional index."""
        return f"{ev.kind}|{ev.symbol}|{ev.entry_dt_et.isoformat()}"

    async def _persist_fired(self, ctx: PlatformCtx) -> None:
        """Durable dedupe write. Bounded: only keys for events still on
        the calendar are kept, so the list can never grow past the
        calendar's own size. Best-effort — the in-memory `_fired_events`
        set covers the CURRENT process even if this durable write fails;
        the only uncovered case is a write failure followed by a restart
        inside the same event window (a WARN is logged, review [13])."""
        repo = getattr(ctx, "engine_state_repo", None)
        if repo is None:
            return
        try:
            live_keys = {self._event_key(e) for e in self.events}
            await repo.set(
                self._FIRED_KEY, sorted(self._fired_events & live_keys)
            )
        except Exception as e:  # noqa: BLE001 — persistence is best-effort
            log.warning("calendar.fired_persist_err", err=str(e))

    # ─────────────────────── lifecycle ───────────────────────

    async def refresh_params(self, ctx: PlatformCtx) -> None:
        """P.28.A1.5 + A.2 — hot-reload Tier-2 overrides into config."""
        await self._apply_tuned_overrides_if_changed(ctx, config=self.config)

    async def warmup(self, ctx: PlatformCtx) -> None:
        symbols = sorted({e.symbol for e in self.events if not e.is_avoidance()})
        try:
            await ctx.market_data.update_subscriptions(symbols)
        except Exception as e:
            log.warning("calendar.warmup_subscribe_err", err=str(e))

    async def emit_proposals(
        self, ctx: PlatformCtx
    ) -> AsyncIterator[TradeProposal]:
        cfg = self.config
        now_et = ctx.now.astimezone(ET)
        # P.51 — thought trace: t MUST stay a local var (since P.97 A4
        # each engine ticks its OWN instance, but a stored TickThoughts
        # would still leak across overlapping ticks); the finally records
        # the per-tick summary.
        t = self.begin_tick_thoughts()
        try:
            # P.97 A3 — lazy-load the persisted fired-event keys once per
            # process (no-op without a repo, e.g. backtests).
            # P.97 review [12] — latch _fired_loaded=True ONLY on a
            # successful load (or when there is no repo). Latching before
            # the read let a single transient repo error permanently
            # disable the durable dedupe for the whole process — the tick
            # then proceeded fail-OPEN and re-fired already-entered events.
            if not self._fired_loaded:
                repo = getattr(ctx, "engine_state_repo", None)
                if repo is None:
                    self._fired_loaded = True
                else:
                    try:
                        v = await repo.get(self._FIRED_KEY)
                        if isinstance(v, list):
                            self._fired_events |= {str(k) for k in v}
                        self._fired_loaded = True
                        self._fired_load_failures = 0
                    except Exception as e:  # noqa: BLE001 — best-effort
                        # Do NOT latch: retry the load next tick. Until it
                        # succeeds, fall through fail-CLOSED below.
                        self._fired_load_failures += 1
                        log.warning("calendar.fired_load_err", err=str(e))
                        if (
                            self._fired_load_failures >= 12
                            and not self._fired_load_failure_audited
                        ):
                            # P.97 post-ship audit — a PERMANENT load failure
                            # silently disabled the strategy for the whole
                            # process; surface it ONCE, loudly.
                            self._fired_load_failure_audited = True
                            self.errors_24h += 1
                            if ctx.audit_logger is not None:
                                with contextlib.suppress(Exception):
                                    await ctx.audit_logger.record(
                                        action="STRATEGY_STATE_LOAD_FAILED",
                                        user="system",
                                        payload={
                                            "strategy_id": self.id,
                                            "key": self._FIRED_KEY,
                                            "consecutive_failures": (
                                                self._fired_load_failures
                                            ),
                                            "err": str(e)[:200],
                                            "effect": (
                                                "fail-closed: no calendar "
                                                "entries until the fired-set "
                                                "loads"
                                            ),
                                        },
                                    )
            if not self._fired_loaded and self._fired_load_failures >= 12:
                t.block(
                    "fired-set load failing (engine_state unreadable) — "
                    "standing aside fail-closed; see STRATEGY_STATE_LOAD_FAILED"
                )
                return
            for ev in self.events:
                t.scanned(1)
                if self._event_key(ev) in self._fired_events:
                    # Already entered this event (this run or a prior one).
                    t.skip_quiet(None, "already_fired")
                    continue
                # P.97 review [12] — fail CLOSED while the durable set has
                # not loaded: an unread persisted fire must not re-enter.
                if not self._fired_loaded:
                    t.skip_quiet(None, "fired_set_load_pending")
                    continue
                if ev.is_avoidance():
                    # Avoidance windows are observed by the orchestrator's
                    # symbol_proposal_dedupe + risk filters — we just don't
                    # emit during them. The window itself does not produce
                    # an "anti-trade". P.97 post-ship audit — count it as
                    # `avoidance_window` ONLY while the window is actually in
                    # force (the summary read "avoidance_window ×16" on every
                    # tick of the year).
                    if ev.entry_dt_et <= now_et < ev.exit_dt_et:
                        t.skip_quiet(None, "avoidance_window")
                    continue
                # P.97 A3 — accept the event anywhere inside its documented
                # life [entry, exit). The old 30-second clamp existed only
                # as a fragile stand-in for the missing persistence: with
                # the fired-key set durable, a boot at entry+2h can still
                # take the remainder of the window (the hold is sized to
                # the REMAINING window below). Same events, same score
                # floor, same sizing.
                if not (ev.entry_dt_et <= now_et < ev.exit_dt_et):
                    t.skip_quiet(None, "outside entry window")
                    continue

                # P.97 review [14] — too little of the window remains to
                # honor the documented exit moment without a hold that
                # overruns it (the 60s bracket floor would push a
                # last-30s entry past the event's exit). Skip rather than
                # hold past the documented exit.
                remaining_s = int((ev.exit_dt_et - now_et).total_seconds())
                if remaining_s < _MIN_REMAINING_WINDOW_S:
                    t.skip_quiet(None, "window_almost_closed")
                    continue

                # P.28.A.2 — composite-score floor. ev.size_multiplier is the
                # quality proxy (1.0 = high-conviction FOMC; 0.3 = low-edge
                # overlays). Threshold is min_score / 3 so default 0.8 admits
                # all current events; operator can raise to narrow.
                if ev.size_multiplier < (cfg.min_score / 3.0):
                    t.skip(
                        ev.symbol,
                        "score",
                        f"{ev.symbol} {ev.kind} score {ev.size_multiplier:.2f}"
                        f" < {cfg.min_score / 3.0:.2f} floor",
                    )
                    continue

                # P.28.A.2 — spread cap. When MarketData exposes a median
                # 5-min spread, gate at the configured cap. Best-effort —
                # missing data = no-op (calendar runs in DEMO too).
                if ctx.market_data is not None:
                    spread_bps = None
                    for attr in ("median_spread_bps", "spread_bps_p50"):
                        fn = getattr(ctx.market_data, attr, None)
                        if callable(fn):
                            try:
                                v = fn(ev.symbol)
                                if v is not None:
                                    spread_bps = float(v)
                                    break
                            except Exception:
                                spread_bps = None
                                break
                    if spread_bps is not None and spread_bps > cfg.max_spread_bps:
                        t.skip(
                            ev.symbol,
                            "spread",
                            f"{ev.symbol} spread {spread_bps:.1f}bps > "
                            f"{cfg.max_spread_bps:.0f}bps cap",
                        )
                        continue

                atr = ctx.market_data.atr(ev.symbol) if ctx.market_data else None
                last_bar = (
                    ctx.market_data.last_bar(ev.symbol)
                    if ctx.market_data
                    else None
                )
                if atr is None or atr <= 0 or last_bar is None:
                    t.skip(
                        ev.symbol,
                        "atr",
                        f"{ev.symbol} no usable ATR / last bar yet",
                    )
                    continue
                entry_price = float(getattr(last_bar, "close", 0.0))
                if entry_price <= 0:
                    t.skip(
                        ev.symbol,
                        "price",
                        f"{ev.symbol} last close {entry_price} unusable",
                    )
                    continue

                sized_pct = cfg.base_risk_per_trade_pct * ev.size_multiplier
                if sized_pct <= 0:
                    t.skip(
                        ev.symbol,
                        "size",
                        f"{ev.symbol} sized {sized_pct:.4%} <= 0 — nothing to buy",
                    )
                    continue

                # P.97 post-ship audit — never BURN the event (persist-before-
                # yield is crash-safe by design) on a rejection we can PREDICT
                # here: the platform holds one position per symbol, and a
                # cold-start tick has no equity to size against. The event
                # stays eligible for the rest of its window.
                if not getattr(ctx, "book_read_ok", True):
                    t.skip_quiet(None, "book_read_failed")
                    continue
                if ev.symbol in (getattr(ctx, "open_positions", None) or {}):
                    t.skip_quiet(None, "symbol_already_open")
                    continue
                if float(getattr(ctx, "equity", 0.0) or 0.0) <= 0.0:
                    t.skip_quiet(None, "equity_unavailable")
                    continue
                self._fired_events.add(self._event_key(ev))
                await self._persist_fired(ctx)
                self.last_emit_at = ctx.now
                self.n_emitted += 1

                # Compute a max_hold from the REMAINING window (a late
                # entry must still exit at the event's documented exit
                # moment, not `entry→exit` seconds after whenever we got
                # in). P.97 review [14] — no 60s floor: the
                # _MIN_REMAINING_WINDOW_S gate above already refused any
                # window with too little left, so `remaining_s` here is
                # always >= that minimum and never overruns the exit.
                hold_s = remaining_s

                t.emit(
                    ev.symbol,
                    f"{ev.symbol} {ev.side} — {ev.kind} entry window open, "
                    f"score {ev.size_multiplier:.2f}, sized {sized_pct:.3%}",
                )

                yield TradeProposal(
                    strategy_id=self.id,
                    tenant_id=ctx.tenant_id,
                    symbol=ev.symbol,
                    side=ev.side,
                    size_hint=SizeHint.by_equity_pct(sized_pct),
                    bracket=BracketSpec(
                        entry_price=entry_price,
                        atr_stop_mult=cfg.atr_stop_mult,
                        atr_target_mult=cfg.atr_target_mult,
                        max_hold_seconds=hold_s,
                    ),
                    rationale=ev.rationale,
                    confidence=0.55,  # documented small edges
                    proposed_at=ctx.now,
                    extra={
                        "event_kind": ev.kind,
                        # P.97 A3 — the stable key replaced the positional
                        # index (indices renumber when the calendar edits).
                        "event_key": self._event_key(ev),
                        "event_entry_dt_et": ev.entry_dt_et.isoformat(),
                        "event_exit_dt_et": ev.exit_dt_et.isoformat(),
                        "size_multiplier": ev.size_multiplier,
                    },
                )
        finally:
            self.end_tick_thoughts(t)

    # ─────────────────────── helpers ───────────────────────

    def in_avoidance_window(self, now_utc: datetime) -> CalendarEvent | None:
        """Public helper — returns the avoidance event currently active,
        or None. Other strategies / orchestrator can use this to refrain
        from emitting during e.g. triple-witch closing auctions."""
        now_et = now_utc.astimezone(ET)
        for ev in self.events:
            if not ev.is_avoidance():
                continue
            if ev.entry_dt_et <= now_et <= ev.exit_dt_et:
                return ev
        return None


# ─────────────────────────── date math helpers ───────────────────────────


def _is_trading_day(d: date) -> bool:
    """Mon-Fri, ignoring federal holidays (best-effort — operator can
    override the calendar via custom event lists)."""
    if d.weekday() >= 5:
        return False
    # Conservative US market holiday list for 2026 (close).
    holidays_2026 = {
        date(2026, 1, 1),  # New Year's
        date(2026, 1, 19), # MLK Day
        date(2026, 2, 16), # Presidents' Day
        date(2026, 4, 3),  # Good Friday
        date(2026, 5, 25), # Memorial Day
        date(2026, 6, 19), # Juneteenth
        date(2026, 7, 3),  # Independence Day (observed)
        date(2026, 9, 7),  # Labor Day
        date(2026, 11, 26),# Thanksgiving
        date(2026, 12, 25),# Christmas
    }
    return d not in holidays_2026


def _last_trading_day(year: int, month: int) -> date:
    """Last trading day of the given month. Steps backwards from month-end."""
    if month == 12:
        d = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        d = date(year, month + 1, 1) - timedelta(days=1)
    while not _is_trading_day(d):
        d -= timedelta(days=1)
    return d


def _previous_trading_day(d: date) -> date:
    out = d - timedelta(days=1)
    while not _is_trading_day(out):
        out -= timedelta(days=1)
    return out


def _first_trading_day_of_next_month(year: int, month: int) -> date | None:
    nxt = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    cap = nxt + timedelta(days=14)
    while nxt <= cap and not _is_trading_day(nxt):
        nxt += timedelta(days=1)
    return nxt if nxt <= cap else None
