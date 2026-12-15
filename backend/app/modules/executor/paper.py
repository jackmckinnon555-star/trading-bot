"""PaperExecutor — bracket submission + fill tracking against Alpaca paper.

Step 14 acceptance:
  - submit(plan, score, tags) posts a bracket to Alpaca paper.
  - Persists trade row as OPEN tagged with all signal context.
  - on_fill callback records slippage to slippage_log.
  - Slippage > 15 bps logs WARN.

Wire-up: BotEngine wires `alpaca.on_fill(self._on_fill)` to this executor's
`handle_fill()` method. The PaperExecutor itself doesn't subscribe to Alpaca
events — it stays passive so unit tests can drive `handle_fill` directly.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncio
import contextlib
import inspect
import math
import structlog

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo, close_trade_if_open
from app.modules.market_data.alpaca_client import (
    AlpacaCircuitOpen,
    AlpacaClient,
    BrokerCallTimeout,
    BrokerSubmitAmbiguous,
    _is_held_qty_reject,
    _is_order_state_reject,
    _is_transient_drop,
)
from app.modules.market_data.models import BracketRequest, Fill
from app.modules.risk.bracket_guard import enforce_bracket_sides, round_price
from app.modules.risk.sizing import OrderPlan

log = structlog.get_logger("executor.paper")
SLIPPAGE_WARN_BPS = 15.0

# P.70.B — spread-aware execution (PAPER/LIVE only; DEMO is untouched). A plain
# MARKET entry has unbounded slippage on a fast tick — it can fill far through
# the displayed touch with no cap, which is a real net-edge leak on the
# thin-edge proven strategies (PAIRS/ORB). A marketable LIMIT fills like a
# market order in liquid names (it crosses the far touch) but CAPS the worst
# fill, removing that tail. The buffer is set THROUGH the touch so it still
# fills in normal conditions; a missing / stale quote or a bracket-invalidating
# price falls back to a plain market entry so a trade is never silently blocked.
# A pathologically-wide live spread (a transient illiquid moment between the
# strategy's evaluation and this submit) skips the entry entirely.
MARKETABLE_LIMIT_BUFFER_BPS = 15.0   # cross the touch by ~15 bps...
MARKETABLE_LIMIT_MIN_OFFSET = 0.02   # ...but at least 2 cents (sub-$15 names)
MAX_ENTRY_SPREAD_BPS = 100.0         # skip the entry if the live spread > 1%
# P.98 (review) — the oldest ring bar accepted as a close-slippage reference.
RING_CLOSE_MAX_AGE_S = 15 * 60
# P.98 review2 [C3] — the longest close() waits for its breaker-neutral
# reference quote before sending the close without one (the measurement is
# optional; the exit is not).
CLOSE_REFERENCE_TIMEOUT_S = 1.0
# P.98 review 3 — a real Alpaca `close_position` returns the order it just
# ACCEPTED, normally with no fill price yet, so the exit was marked from the
# pre-close quote and exit slippage was never measured on PAPER/LIVE closes.
# close() now reads the close order back a few times (first read immediate,
# then every CLOSE_FILL_POLL_DELAY_S) and uses the broker's own fill when it
# reports one; otherwise it keeps the quote mark and a NULL measurement.
CLOSE_FILL_POLL_ATTEMPTS = 3
CLOSE_FILL_POLL_DELAY_S = 0.5
# P.99 INC-1 — close() cancels the bracket legs before close_position, but a
# cancel settles asynchronously. When cancels were ACCEPTED and the close was
# still refused because the shares are held, poll the entry order (nested)
# until its legs report terminal — at most LEG_RELEASE_POLL_ATTEMPTS reads,
# LEG_RELEASE_POLL_S apart (~1.5 s) — before the one retry, instead of
# retrying straight into the same refusal.
LEG_RELEASE_POLL_S = 0.25
LEG_RELEASE_POLL_ATTEMPTS = 6
# Leg statuses after which the leg no longer holds shares.
_LEG_RELEASED = frozenset(
    {"canceled", "cancelled", "expired", "rejected", "filled", "replaced", "done_for_day"}
)
# P.99 INC-3 — how many times close() may ask the broker for the legs of a
# trade it never indexed (per trade, per process) before it stops asking.
INDEX_FETCH_MAX_ATTEMPTS = 3
# P.99 INC-2 — entry-order statuses that prove the order can never fill. The
# same set as Reconciler.TERMINAL_NO_FILL (pinned by a test).
TERMINAL_NO_FILL = frozenset({"canceled", "cancelled", "rejected", "expired"})


@dataclass(slots=True)
class SubmitResult:
    trade_id: int
    alpaca_order_id: str
    client_order_id: str


class PaperExecutor:
    def __init__(
        self,
        *,
        alpaca: AlpacaClient,
        trades: TradesRepo,
        slippage: SlippageRepo,
        broadcaster=None,
        mode: str | None = None,
        live_ceilings=None,
        intraday_margin=None,
        live_lock=None,
        audit_logger=None,
        engine_state_repo=None,
        market_data=None,
    ):
        self.alpaca = alpaca
        self.trades = trades
        self.slippage = slippage
        self.broadcaster = broadcaster
        # P.98 B2 (review) — the market-data facade, read ONLY by the
        # close-slippage fallback reference (the last ring close). It was
        # never wired, so that documented fallback was dead code; lifespan
        # and both soft_restart branches now pass it.
        self.market_data = market_data
        # P.91 — best-effort audit sink for the executor-side LIVE safety
        # events (LIVE_ACCOUNT_BLOCKED / LIVE_VENUE_MISMATCH /
        # LIVE_PDT_HEADROOM_BLOCKED). None in tests / DEMO.
        self._audit_logger = audit_logger
        # Rate-limits for the CRITICAL audits above (they'd otherwise fire
        # on every blocked proposal every tick): once per ET day for the
        # account/venue states, once per 15 min for PDT headroom.
        self._acct_blocked_audit_day = None
        self._venue_mismatch_audit_day = None
        # Review C2 — a None sentinel (NOT 0.0): time.monotonic() is seconds
        # since OS boot on Windows/Linux, so `now - 0.0 > 900` was False for
        # the first 15 min after a reboot and the very first CRITICAL PDT
        # audit of the day was silently dropped.
        self._pdt_audit_monotonic: float | None = None
        # P.91 — the ONE LiveTradingLock evaluator (`app.state.live_lock`),
        # consulted on EVERY LIVE submit: all seven gates must pass (report
        # cached ≤30 s); an evaluation error FAILS CLOSED. Injected by
        # lifespan + soft_restart; None only in tests / DEMO / PAPER where
        # the LIVE branch never runs. When mode is LIVE and no lock was
        # injected, submit refuses (fail closed) — see `submit`.
        self._live_lock = live_lock
        # P.91 — why the last submit was refused (executor-side gates), so
        # the orchestrator can audit `executor_blocked:<reasons>` instead of
        # a bare "executor returned None". Cleared on a successful submit.
        self.last_block_reasons: list[str] = []
        # P.60.F — terminal hard caps enforced at submit for LIVE orders
        # (the fully-built `live_pre_flight`/`check_live_ceilings` gate had
        # ZERO callers, so LIVE had no ceiling/equity/bracket enforcement at
        # the broker boundary). Defaults to the documented Step-50 caps
        # ($5k position / 3 concurrent / $500 daily risk / 10 trades).
        from app.modules.risk.live_ceilings import LiveCeilingConfig

        self._live_ceilings = live_ceilings or LiveCeilingConfig()
        # P.60.F (p41.9.1) — in-memory daily aggregates so the
        # max_daily_dollar_risk / max_trades_per_day ceilings are FUNCTIONAL
        # (they were dead — the gate passed 0). Reset on the ET-day boundary;
        # a LIVE restart resets to 0 (a fresh-day count is correct, and the
        # per-order caps + DailyLossBreaker still bind through that gap).
        self._live_day = None  # ET date the counters belong to
        self._live_trades_today: int = 0
        self._live_risk_today: float = 0.0
        # P.100 C7 — order id -> (booked_risk, qty, stop) for the entries
        # whose risk was counted at the WORST-CASE entry price. Trued up to
        # the real fill by `_true_up_live_risk`; bounded (drop-oldest).
        self._live_risk_booked: dict[str, tuple[float, int, float]] = {}
        # P.100 review C08 — per-order (filled qty, filled notional) so a partial
        # entry trues up once, at its blended price.
        self._live_risk_fills: dict[str, tuple[int, float]] = {}
        # P.91 Batch 7 review — those counters used to be memory-only, so a
        # restart mid-session reset `max_trades_per_day` / the daily $-risk
        # cap to zero: on a restart-heavy box (crash, Windows update, an
        # operator quit-and-relaunch) a 10-trade LIVE day could become 20.
        # They are now DB-backed, keyed by the ET date they belong to, and
        # hydrated lazily inside the gate (never in __init__ — the P.90
        # liquidation-id / reconciler-watermark pattern) so construction
        # stays sync and test doubles without a repo are unaffected.
        self._engine_state_repo = engine_state_repo
        self._live_counters_loaded = False
        # P.100 P0.4 — the exception type of the last failed counter read,
        # surfaced in the refusal reason. None once a read succeeds.
        self._live_counters_err: str | None = None
        # ET date of the last LIVE_DAILY_COUNTERS_UNAVAILABLE audit, so a
        # permanent halt is loud once a day rather than once a tick.
        self._live_counters_audit_day: str | None = None
        # P.91 Batch 7 second-pass review — strategy ticks run under
        # asyncio.gather, so N strategies' proposals genuinely interleave at
        # every await. That made the LIVE daily caps racy in two ways:
        #   * the hydrate set `_live_counters_loaded = True` BEFORE its await,
        #     so a proposal arriving mid-restore evaluated the caps against
        #     0 trades / $0 risk — the ceilings were simply absent on the
        #     first tick after a restart;
        #   * the gate READ the counters and `submit()` incremented them a
        #     broker round-trip later, so two proposals could both pass at
        #     count 9 with a cap of 10.
        # One lock covers both: the hydrate, and the read→submit→increment
        # span. Serializing LIVE submits is the correct trade — the cap is
        # ~10 orders a day and an over-shoot is real money.
        self._live_counters_lock = asyncio.Lock()
        # P.62 — aggregate exposure-ratio (margin) backstop for LIVE submits,
        # the half of the live pre-flight that wasn't wired. Stateless for the
        # ratio check we use (PDT day-counting is unused here). Self-constructs
        # a default monitor so no extra lifespan wiring is needed.
        from app.modules.risk.intraday_margin_monitor import IntradayMarginMonitor

        self._intraday_margin = intraday_margin or IntradayMarginMonitor()
        # P.62 / P.91 review C1 — same-tick accounting, TWO different bases:
        #
        #   * `_live_pending_value` — Σ |qty·entry| of every order submitted
        #     THIS tick. Folded ONLY into the LIVE margin (exposure-ratio)
        #     check, whose base is the broker's `list_positions` (FILLS only,
        #     so a just-submitted order is genuinely missing from it).
        #   * `_live_pending_opens` / `_untracked_pending_value` — orders the
        #     broker ACCEPTED but whose OPEN row failed to persist (the
        #     `trades.insert` failure path). Folded into the OWN-BOOK counts
        #     (LIVE concurrent cap, PAPER concurrent + exposure, PDT pending
        #     day trades). Every successfully-persisted submit is ALREADY an
        #     OPEN row in `trades.list_open()`, so counting it here as well
        #     double-counted it: the third same-tick LIVE entry was refused
        #     at 2 open with cap 3, with a false `concurrent(4>=3)` audit
        #     (the orchestrator's own entry gate had this exact fix at
        #     P.90; the executor mirrors did not).
        #
        # The orchestrator resets all three once per tick.
        self._live_pending_opens: int = 0
        self._live_pending_value: float = 0.0
        self._untracked_pending_value: float = 0.0
        # P.91 Batch 5 — the untracked counters above USED to be zeroed by
        # `reset_tick_pending` along with the genuine same-tick value, so a
        # broker-accepted order whose row failed to persist protected the
        # gates for exactly one 5-second tick and then vanished from the
        # book's arithmetic entirely — while the position was still real at
        # the broker and still absent from `trades`. (Pre-P.91 the reconciler
        # accidentally covered the window; Batch 4's source-scoped
        # `list_open` removed that backstop, and R6 restored only part of it.)
        # The record is now DURABLE: {order_id -> {symbol, notional, at}},
        # carried across ticks and purged only on EVIDENCE — the book row
        # appears (the reconciler adopted it) — or after a TTL far longer
        # than the reconciler's 30s cadence, so a rejected order can never
        # starve entries forever.
        self._untracked_orders: dict[str, dict[str, Any]] = {}
        # P.100 review C01 — trades whose CLOSE timed out (outcome unknown):
        # trade_id -> the UTC moment it happened. While a trade is here,
        # close() never re-sends a close until the broker's own order list
        # shows no close for it (see `_close_unverified_is_clear`).
        self._close_unverified: dict[int, datetime] = {}
        # P.101 review 5 — what each guarded close was: the qty it was sent
        # for and its order id when the broker returned one. A guard that
        # matched only the row's CURRENT qty missed a close sent for another
        # qty, and one without an id had to be found in a truncated page.
        self._close_unverified_meta: dict[int, list[dict[str, Any]]] = {}
        # P.101 review 5 — trades whose close is running right now. A second
        # close of the same trade (a double click, a stalled tick's sweep, the
        # kill switch) is refused instead of sending another close.
        self._closing: set[int] = set()
        # P.101 review 6 — close order ids of guards already settled, with
        # the trade each belonged to. A later guard lookup must never take
        # another row's close for its own. Persisted with the guards.
        self._settled_close_ids: dict[str, int] = {}
        # P.101 review 6 — guards dropped before the persisted guards could
        # be read. The late read must not bring them back.
        self._guards_dropped_unloaded: set[int] = set()
        # P.101 review 7 — a close held because the stored guards could
        # not be read is audited (CRITICAL) once, not per sweep.
        # P.101 review 9 — once per ET day while the hold lasts, keyed on
        # the day (the LIVE_DAILY_COUNTERS_UNAVAILABLE pattern): the badge
        # counts only the past hour, and a write that failed is tried again.
        self._guards_unread_audit_day: str | None = None
        # P.101 review 8 — the same for an entry held for that reason.
        self._entry_guards_unread_audit_day: str | None = None
        # P.100 verification V03 — both records above are real-money guards
        # (no second close for a close that may have landed; no second entry
        # on a symbol with an order the book cannot see). In memory only,
        # a soft restart or relaunch re-armed exactly the double close and
        # double entry they exist to stop. They are now persisted per mode in
        # engine_state and merged back in on the next process's first
        # `rehydrate_order_index()`.
        self._guards_loaded = False
        self._guard_persist_tasks: set[Any] = set()
        # P.26 — `mode` is the runtime mode at the time the executor
        # was wired ("DEMO" / "PAPER" / "LIVE"). Stamped onto the
        # `trades.source` column so shadow-DEMO trades are
        # distinguishable from real PAPER/LIVE history once the bot
        # graduates. Defaults to None to preserve backwards
        # compatibility with existing callers (paper.py treats None
        # as the legacy "LIVE" tag).
        self.mode = (mode or "").upper() or None

        # Map alpaca order id → trade row id (so we can resolve fills fast).
        # P.57 — this now includes the bracket's CHILD legs (stop-loss /
        # take-profit), not just the parent. Real Alpaca emits a child-leg
        # fill on the child's OWN order id with no `leg` tag, so without
        # registering the child ids here `handle_fill` could not resolve a
        # stop/target exit and the trade only closed ~30-60s later via the
        # Reconciler.
        self._order_index: dict[str, int] = {}
        # P.57 — every alpaca order id (parent + child legs) owned by a
        # trade, so a close can purge ALL of them from `_order_index` in one
        # shot (no stale child id leaking after the sibling leg cancels).
        self._trade_order_ids: dict[int, set[str]] = {}
        # P.57 — the subset that are bracket CHILD legs (stop/target). A
        # fill arriving on a child id IS a stop/target hit (classify the
        # reason by price); a flipped-side fill on the PARENT id is a
        # max-hold / close-all (reason stays CLOSE).
        self._leg_ids: set[str] = set()
        # P.99 INC-3 — per-trade count of the broker fetches close() made for a
        # trade it never indexed (bounded by INDEX_FETCH_MAX_ATTEMPTS).
        self._index_fetch_attempts: dict[int, int] = {}
        # P.90 B4 — async callback invoked with the CLOSED trade row after
        # each close persists. Lifespan wires it to
        # orchestrator.fanout_close, which had ZERO callers — so the PAIRS
        # consecutive-loser kill, the adaptive learner, and
        # slot.open_trade_ids upkeep were all dead. Best-effort only.
        self.on_close = None
        # P.101 review 6 — a close whose answer was lost can still come back
        # after the call gave up. Its order id then settles the guard
        # directly instead of a match on symbol, side and qty.
        _set_late = getattr(self.alpaca, "set_late_close_listener", None)
        if callable(_set_late):
            with contextlib.suppress(Exception):
                _set_late(self._on_late_close)

    async def _notify_close(self, trade_id: int) -> None:
        """P.90 B4 — fan the freshly-CLOSED trade out to the orchestrator
        (strategy.on_close + adaptive learner). Never breaks the close."""
        cb = self.on_close
        if cb is None:
            return
        try:
            row = await self.trades.get(trade_id)
            if row is not None:
                await cb(row)
        except Exception as e:
            log.warning("paper.on_close_cb_err", trade_id=trade_id, err=str(e))

    # ── P.91 — executor-side LIVE safety helpers ─────────────────────────

    async def _audit(self, action: str, payload: dict[str, Any]) -> bool:
        """Best-effort audit emission (never breaks a submit).

        P.101 review 9 — False when nothing was recorded (no logger, or the
        logger raised), so a once-a-day audit can be tried again."""
        al = self._audit_logger
        if al is None:
            return False
        try:
            await al.record(action=action, user="system", payload=payload)
        except Exception as e:  # noqa: BLE001
            log.warning("paper.audit_emit_err", action=action, err=str(e))
            return False
        return True

    async def _audit_guards_unread(
        self, day_attr: str, action: str, payload: dict[str, Any]
    ) -> None:
        """P.101 review 9 — the CRITICAL audit of a close or an entry held
        because the saved guards cannot be read, at most once per ET day per
        process while the hold lasts. The day is claimed before the write so
        concurrent refusals do not repeat it, and released when the audit
        call raised, returned False or was cancelled, so the next refusal
        tries again. A database insert the logger swallows is logged
        (`audit.db_write_err`) and not retried; the JSONL line and the
        alert still go out (P.101 review 11)."""
        day = str(self._et_today())
        prev = getattr(self, day_attr, None)
        if prev == day:
            return
        setattr(self, day_attr, day)
        # P.101 review 10 — released in a finally: a refusal cancelled while
        # the write was in flight (a stop mid-sweep) left the day claimed and
        # nothing was audited again that day while the hold went on.
        ok = False
        try:
            ok = (await self._audit(action, payload)) is not False
        finally:
            if not ok and getattr(self, day_attr, None) == day:
                setattr(self, day_attr, prev)

    @staticmethod
    def _broker_venue(alpaca: Any) -> str | None:
        """'paper' | 'live' | None (unknown). Reads the public `venue`
        property first, then the private `_paper` flag; anything else
        (DemoBroker, a duck-typed test double) is UNKNOWN."""
        v = getattr(alpaca, "venue", None)
        if isinstance(v, str):
            return v.lower()
        p = getattr(alpaca, "_paper", None)
        if isinstance(p, bool):
            return "paper" if p else "live"
        return None

    def _et_today(self):
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo

        return _dt.now(ZoneInfo("America/New_York")).date()

    async def _own_open_pending_day_trades(self) -> int:
        """P.91 review C3 — day trades this install has ALREADY committed to
        but the broker has not counted yet: own OPEN LIVE rows entered TODAY
        (ET) whose horizon ends before today's close. Alpaca's
        `daytrade_count` increments only when a round trip CLOSES, and the
        own-book fallback counts CLOSED rows only — so with count=2 the gate
        would let a 3rd AND a 4th intraday entry through (each is force-
        flattened by the EOD pass → 4 day trades → the real account is
        flagged PDT for 90 days).

        Rules (conservative): a row counts when it was entered today ET and
        either has no stored horizon or its horizon (entry + max_hold) ends
        by 16:00 ET today. Multi-day rows entered today do NOT count.
        Persist-failed (untracked) submits this tick count as well.
        Raises on a book-read failure (the caller fails CLOSED)."""
        from datetime import datetime as _dt, timedelta as _td
        from zoneinfo import ZoneInfo

        et = ZoneInfo("America/New_York")
        today = _dt.now(et).date()
        # P.91 Batch 7 SECOND-PASS review — REVERTED to a 16:00 FLOOR.
        #
        # The first pass swapped the hardcoded 16:00 for the broker's real
        # close so this agreed with the TIF chooser. That was the wrong
        # goal: the two gates ask different questions. The TIF chooser asks
        # "should this order get GTC legs?"; this count asks "will this
        # position be closed TODAY?" — and on an early-close day the P.90
        # EOD pass force-flattens every OPEN row of an INTRADAY strategy at
        # the real close regardless of its horizon. Using the earlier close
        # therefore DROPPED rows that do become day trades, handing the
        # account PDT headroom it does not have — the one direction that
        # ends in a 90-day pattern-day-trader flag on real money.
        #
        # The floor keeps the conservative answer on a normal day (identical
        # to before) and on an early close (counts the rows the EOD pass
        # will flatten), and would only ever use a LATER real close.
        _real_close = self._next_close_et()
        _fallback = _dt.combine(today, _dt.min.time(), tzinfo=et).replace(hour=16)
        close_et = (
            max(_real_close, _fallback)
            if _real_close is not None and _real_close.date() == today
            else _fallback
        )
        rows = list(await self.trades.list_open(source="LIVE"))
        n = 0
        for r in rows:
            entry = getattr(r, "entry_time", None)
            if entry is None:
                continue
            if getattr(entry, "tzinfo", None) is None:
                entry_et = entry.replace(tzinfo=UTC).astimezone(et)
            else:
                entry_et = entry.astimezone(et)
            if entry_et.date() != today:
                continue
            mh = getattr(r, "max_hold_seconds", None)
            if mh is None:
                n += 1
                continue
            try:
                horizon_end = entry_et + _td(seconds=int(mh))
            except (TypeError, ValueError):
                n += 1
                continue
            if horizon_end <= close_et:
                n += 1
        return n + int(self._live_pending_opens)

    async def _live_pdt_headroom_block(
        self, *, acct: Any, equity: float, intraday: bool
    ) -> str | None:
        """P.91 — PDT headroom for a sub-$25k margin account. Applies ONLY
        to plans that close intraday (the same `_horizon_crosses_close`
        signal that already picks day-vs-GTC TIF); MULTI_DAY entries are
        exempt (a rare same-day stop-out is an accepted + documented
        residual). Source of the day-trade count, in order:
          1. the broker's own `daytrade_count` (authoritative — it sees the
             operator's manual day trades too),
          2. this install's own CLOSED same-day round trips over the
             trailing 5 business days (a FLOOR, never a ceiling),
        PLUS (review C3) the day trades this install has already committed
        to but the broker hasn't counted yet — own OPEN intraday rows
        entered today + untracked same-tick submits.
        A broker `pattern_day_trader` flag on a sub-$25k account means
        the broker will refuse the closing leg → treated as zero headroom.
        Returns the block reason or None."""
        cfg = self._live_ceilings
        if not bool(getattr(cfg, "pdt_rule_active", True)):
            return None
        if not intraday:
            return None
        if equity >= 25_000.0:
            return None
        pdt_flag = bool(getattr(acct, "pattern_day_trader", False) or False)
        if pdt_flag:
            return "pdt:flagged_under_25k"
        count: int | None = None
        raw = getattr(acct, "daytrade_count", None)
        if raw is not None:
            try:
                count = int(raw)
            except (TypeError, ValueError):
                count = None
        source = "broker"
        if count is None:
            source = "own_book"
            try:
                count = int(
                    await self.trades.count_same_day_round_trips(
                        days=5, source="LIVE"
                    )
                )
            except Exception as e:  # noqa: BLE001
                # Fail SAFE: with neither counter readable we cannot prove
                # headroom, so we block (a missed intraday entry is the
                # cheap error; a 4th day trade is a 90-day restriction).
                return f"pdt:count_unavailable({type(e).__name__})"
        try:
            pending = await self._own_open_pending_day_trades()
        except Exception as e:  # noqa: BLE001 — fail SAFE
            return f"pdt:pending_unavailable({type(e).__name__})"
        headroom = 3 - count - pending
        if headroom < 1:
            return f"pdt:no_headroom(count={count},pending={pending},src={source})"
        return None

    async def pdt_headroom_view(self, *, acct: Any, equity: float | None) -> dict[str, Any]:
        """P.101 H — the PDT arithmetic of `_live_pdt_headroom_block`, READ-ONLY,
        for the session brief: the count, its source, the day trades already
        committed today, the headroom, and the exact reason the gate would
        give for an intraday entry right now. A parity test pins this to the
        gate; the gate itself is unchanged. Never raises."""
        cfg = self._live_ceilings
        out: dict[str, Any] = {
            "rule_active": bool(getattr(cfg, "pdt_rule_active", True)),
            "applies": False, "count": None, "count_source": None, "pending": None,
            "headroom": None, "block_reason": None, "max_day_trades": 3,
            "window": "5 rolling business days",
        }
        if not out["rule_active"]:
            return out
        if equity is None or equity >= 25_000.0:
            return out
        out["applies"] = True
        if bool(getattr(acct, "pattern_day_trader", False) or False):
            out.update(headroom=0, block_reason="pdt:flagged_under_25k")
            return out
        count: int | None = None
        raw = getattr(acct, "daytrade_count", None)
        if raw is not None:
            try:
                count = int(raw)
            except (TypeError, ValueError):
                count = None
        source = "broker"
        if count is None:
            source = "own_book"
            try:
                count = int(await self.trades.count_same_day_round_trips(days=5, source="LIVE"))
            except Exception as e:  # noqa: BLE001
                out.update(count_source=source, block_reason=f"pdt:count_unavailable({type(e).__name__})")
                return out
        out.update(count=count, count_source=source)
        try:
            pending = await self._own_open_pending_day_trades()
        except Exception as e:  # noqa: BLE001
            out["block_reason"] = f"pdt:pending_unavailable({type(e).__name__})"
            return out
        headroom = 3 - count - pending
        out.update(pending=pending, headroom=max(0, headroom))
        if headroom < 1:
            out["block_reason"] = f"pdt:no_headroom(count={count},pending={pending},src={source})"
        return out

    @staticmethod
    def worst_case_entry(side: str, entry: float) -> float:
        """P.100 C7 — the worst price the broker can pay for this entry.

        The ceilings priced `proposed_position_value` and
        `proposed_dollar_risk` on the PLAN price, while the order goes out
        as a marketable LIMIT through the far touch (P.70.B). The gap is
        basis points — the sizer's 1% cushion absorbs it — but the gate
        should bound what can actually happen, not what was hoped for.

        Derived from `_entry_order_type`'s own guards rather than a fresh
        quote: that call deliberately sits BELOW the risk gates (it does a
        network round-trip), and hoisting it would both lengthen the
        counter-lock span and re-open the ordering the P.95 deadlock came
        from. A spread wider than MAX_ENTRY_SPREAD_BPS skips the entry
        outright, so worst case = the far touch at that cap plus the
        marketable buffer. Strictly conservative in both directions.
        """
        try:
            e = float(entry)
        except (TypeError, ValueError):
            return 0.0
        if e <= 0:
            return e
        slip = e * (
            (MAX_ENTRY_SPREAD_BPS + MARKETABLE_LIMIT_BUFFER_BPS) / 10_000.0
        ) + MARKETABLE_LIMIT_MIN_OFFSET
        return e + slip if (side or "").upper() == "BUY" else max(0.0, e - slip)

    async def _live_ceilings_block(
        self, plan, *, intraday: bool | None = None, levels=None
    ) -> list[str] | None:
        """P.60.F / P.91 — LIVE terminal risk gate. Returns the list of
        failed checks (block the order) or None (allow). LIVE-only; the
        caller guards on mode. Fails SAFE on a broker-read error.

        P.91 order: venue assertion → bracket sanity → account read
        (equity + blocked flags) → own-book open count → margin →
        PDT headroom (intraday, sub-$25k) → equity-relative ceilings.

        `intraday` is the caller's `not _horizon_crosses_close(...)`; None
        (a direct unit-test call) is derived from the plan here.
        """
        from app.modules.risk.live_ceilings import check_live_ceilings

        entry = float(getattr(plan, "entry_price", 0.0) or 0.0)
        # P.95 A4 — price the gate on the bracket the BROKER will hold.
        # `levels` is the repaired bracket, hoisted above this gate; the
        # inline fallback keeps the six tests that call this method
        # directly working, and calls the same pure function so there is
        # no honesty gap between the two paths.
        if levels is None:
            from app.modules.risk.bracket_guard import enforce_bracket_sides as _ebs
            levels = _ebs(
                getattr(plan, "side", "BUY"),
                float(getattr(plan, "entry_price", 0.0) or 0.0),
                float(getattr(plan, "stop_price", 0.0) or 0.0),
                float(getattr(plan, "target_price", 0.0) or 0.0),
                stop_limit=getattr(plan, "stop_limit_price", None),
            )
        stop = float(levels.stop)
        # The RAW stop stays the degenerate-bracket detector below: that
        # check asks "did the strategy emit garbage?", which the repair
        # would mask. Risk pricing uses the repaired `stop` — a
        # different question ("what will the broker actually carry?").
        raw_stop = float(getattr(plan, "stop_price", 0.0) or 0.0)
        qty = int(getattr(plan, "qty", 0) or 0)
        today = None
        # 0. Venue assertion — a LIVE executor MUST sit on a live-venue
        # client. Anything else (paper client, unknown double) is the
        # "wrong venue is one flag away" state P.91 exists to make
        # impossible. CRITICAL audit once/day; blocks every order.
        venue = self._broker_venue(self.alpaca)
        if venue != "live":
            today = self._et_today()
            if self._venue_mismatch_audit_day != today:
                self._venue_mismatch_audit_day = today
                await self._audit(
                    "LIVE_VENUE_MISMATCH",
                    {
                        "mode": "LIVE",
                        "broker_venue": venue,
                        "symbol": getattr(plan, "symbol", None),
                        "note": (
                            "LIVE executor is not on a live-venue broker "
                            "client — every order refused"
                        ),
                    },
                )
            log.error(
                "paper.live_venue_mismatch",
                broker_venue=venue,
                symbol=getattr(plan, "symbol", None),
            )
            return [f"venue_mismatch(broker={venue})"]
        # 1. Bracket sanity (defense-in-depth — enforce_bracket_sides already
        # widened it, but a degenerate bracket must never reach LIVE).
        # P.95 A4 — deliberately on the RAW stop: the repair can turn a
        # degenerate entry==stop plan into a valid bracket, which would
        # silently hide the upstream strategy bug this check exists to
        # surface.
        if abs(entry - raw_stop) < 0.01:
            return [f"bracket:stop_too_close(${abs(entry - raw_stop):.4f})"]
        # 2. Equity + account state from the live account — fail SAFE.
        try:
            acct = await self.alpaca.get_account()
            equity = float(getattr(acct, "equity", 0.0) or 0.0)
        except Exception as e:
            return [f"account_read_failed:{e}"]
        if equity <= 0:
            return ["equity:zero_or_negative"]
        # 2b. P.91 — the broker says the account may not trade. CRITICAL
        # audit once per ET day (the block itself repeats per order).
        if bool(getattr(acct, "trading_blocked", False)) or bool(
            getattr(acct, "account_blocked", False)
        ):
            today = today or self._et_today()
            if self._acct_blocked_audit_day != today:
                self._acct_blocked_audit_day = today
                await self._audit(
                    "LIVE_ACCOUNT_BLOCKED",
                    {
                        "trading_blocked": bool(
                            getattr(acct, "trading_blocked", False)
                        ),
                        "account_blocked": bool(
                            getattr(acct, "account_blocked", False)
                        ),
                        "status": getattr(acct, "status", None),
                        "note": (
                            "broker reports the LIVE account is blocked "
                            "from trading — every order refused until "
                            "the broker clears it"
                        ),
                    },
                )
            return ["account_blocked"]
        # 3. Broker positions for the account-wide margin ratio — FAIL SAFE
        # (the ratio is a terminal cap; an unreadable book cannot prove it).
        try:
            positions = await self.alpaca.list_positions()
            sum_open_mv = sum(
                abs(float(getattr(p, "market_value", 0.0) or 0.0))
                for p in (positions or [])
            )
        except Exception as e:
            return [f"positions_read_failed:{e}"]
        # P.101 review 20 — a row the broker returned without a price, or
        # without a P&L, carries a stand-in market value (the cost basis, or
        # one derived from the P&L): it cannot prove the ratio. Refuse, as
        # p50.1 did (float(None) failed the read there).
        _unpriced = [
            str(getattr(p, "symbol", "?"))
            for p in (positions or [])
            if getattr(p, "pl_known", True) is False
            or getattr(p, "price_known", True) is False
        ]
        if _unpriced:
            return [
                "positions_read_failed:the broker returned no price for "
                + ", ".join(_unpriced[:5])
                + " - the account-wide margin ratio cannot be checked"
            ]
        # 3b. P.91 — the CONCURRENT count is scoped to THIS install's OWN
        # book (`trades.list_open()`), not the raw broker position list: a
        # real account with three manual holdings would otherwise block
        # every bot entry forever. (The margin ratio above stays
        # account-wide by design — margin is a whole-account fact.)
        # Review C9 — scoped to LIVE rows: the DB is one file across modes,
        # so a PAPER row left OPEN across a mode switch must not occupy a
        # real-money concurrent slot.
        try:
            _live_rows = list(await self.trades.list_open(source="LIVE"))
            n_open = len(_live_rows)
            # P.91 Batch 5 — an untracked order the reconciler has since
            # adopted now HAS a row in `_live_rows`; stop double-counting it.
            self._prune_untracked(_live_rows)
        except Exception as e:
            return [f"own_book_read_failed:{e}"]
        # 4. P.62 — aggregate exposure-ratio (margin) backstop: a book that
        # stays under the per-position cap can still push total exposure past
        # the broker's intraday limit. P.62.E2 — fold in same-tick pending
        # NOTIONAL too (list_positions reflects FILLED positions only).
        mc = self._intraday_margin.check(
            equity=equity,
            sum_open_market_value=sum_open_mv + self._live_pending_value,
            new_position_value=abs(qty * entry),
        )
        if not mc.allowed:
            return [f"margin:{mc.reason}"]
        # 5. P.91 — PDT headroom (sub-$25k margin account, intraday plans).
        if intraday is None:
            intraday = not self._horizon_crosses_close(
                int(getattr(plan, "max_hold_seconds", 0) or 0),
                next_close_et=self._next_close_et(),
            )
        pdt = await self._live_pdt_headroom_block(
            acct=acct, equity=equity, intraday=bool(intraday)
        )
        if pdt is not None:
            import time as _time

            now_m = _time.monotonic()
            _last = self._pdt_audit_monotonic
            if _last is None or now_m - _last > 15 * 60:
                self._pdt_audit_monotonic = now_m
                await self._audit(
                    "LIVE_PDT_HEADROOM_BLOCKED",
                    {
                        "symbol": getattr(plan, "symbol", None),
                        "reason": pdt,
                        "equity": round(equity, 2),
                        "note": (
                            "sub-$25k margin account: no pattern-day-trade "
                            "headroom for an intraday entry (max 3 day "
                            "trades per 5 rolling business days)"
                        ),
                    },
                )
            return [pdt]
        # 6. Roll the in-memory daily aggregates at the ET-day boundary so the
        # max_daily_dollar_risk / max_trades_per_day ceilings see today's
        # accumulated total (they were dead — hardcoded 0).
        # P.95 A1 — the _locked variant: submit() already holds
        # _live_counters_lock across this whole gate, and the acquiring
        # variant deadlocked here on the first LIVE order of the process.
        await self._ensure_live_day_locked()
        if self._engine_state_repo is not None and not self._live_counters_loaded:
            # P.100 P0.4 — counters UNKNOWN (the persisted read failed), so
            # today's risk/trade budget cannot be told from a fresh one.
            # Refuse, and say so once per ET day.
            return [await self._note_counters_unavailable()]
        # P.62 / review C1 — the own book already contains every same-tick
        # submit that persisted (the row is written at submit time). Only
        # UNTRACKED submits (broker accepted, row failed to persist) are
        # missing from it — that is all `_live_pending_opens` counts now.
        effective_open = n_open + self._live_pending_opens
        # P.100 C7 — the GATE stays priced on the plan entry, deliberately.
        # P.98 A1/C0 established that a plan must never be REJECTED for a
        # notional it was sized under (that rejection class dropped ~32
        # proposals a window instead of trimming them), and the sizer sizes
        # on the plan price. The marketable-limit gap is basis points, which
        # the sizer's own 1% cushion absorbs. What C7 actually fixes is the
        # COUNTER: the running daily total is booked at the worst entry the
        # broker can pay (below, after a successful submit) and trued up to
        # the real fill, so the budget can never be under-recorded.
        ceil = check_live_ceilings(
            config=self._live_ceilings,
            equity=equity,
            proposed_position_value=abs(qty * entry),
            proposed_qty=qty,
            current_open_positions=effective_open,
            cumulative_dollar_risk_today=self._live_risk_today,
            proposed_dollar_risk=abs(qty * (entry - stop)),
            trades_today=self._live_trades_today,
        )
        return None if ceil.allowed else ceil.failed

    async def _paper_ceilings_block(self, plan) -> list[str] | None:
        """P.90 A3 — PAPER position ceilings. PAPER previously had NO
        notional caps at all (`_live_ceilings_block` is LIVE-only), and the
        EXPENSIVE price tier's ~100× risk-to-notional ratio produced single
        positions up to $93k on a $90k account. Three caps, all scoped to
        THIS install's own book (the shared paper account carries other
        installs' positions):

          1. per-position value ≤ PAPER_MAX_POSITION_VALUE_PCT × equity
          2. own concurrent positions < MAX_CONCURRENT_POSITIONS
          3. own total notional (incl. this order + same-tick pendings)
             ≤ PAPER_MAX_EXPOSURE_RATIO × equity

        Fails SAFE: a broker/book read error blocks the order.
        """
        from app.modules.risk.config import (
            MAX_CONCURRENT_POSITIONS,
            PAPER_MAX_EXPOSURE_RATIO,
            PAPER_MAX_POSITION_VALUE_PCT,
        )

        qty = int(getattr(plan, "qty", 0) or 0)
        entry = float(getattr(plan, "entry_price", 0.0) or 0.0)
        new_value = abs(qty * entry)
        # P.91 — PAPER venue mirror: a LIVE-venue (real-money) client under
        # the PAPER code path is the WORST reachable state (PAPER ceilings,
        # PromotionGate paper bypass = every strategy trades, trades tagged
        # PAPER). Unknown venues (DemoBroker fallback / test doubles) pass —
        # only a positively-identified live client is refused.
        venue = self._broker_venue(self.alpaca)
        if venue == "live":
            today = self._et_today()
            if self._venue_mismatch_audit_day != today:
                self._venue_mismatch_audit_day = today
                await self._audit(
                    "PAPER_VENUE_MISMATCH",
                    {
                        "mode": "PAPER",
                        "broker_venue": venue,
                        "symbol": getattr(plan, "symbol", None),
                        "note": (
                            "PAPER executor is on a LIVE-venue broker "
                            "client — every order refused"
                        ),
                    },
                )
            log.error(
                "paper.paper_venue_mismatch",
                broker_venue=venue,
                symbol=getattr(plan, "symbol", None),
            )
            return [f"venue_mismatch(broker={venue})"]
        try:
            acct = await self.alpaca.get_account()
            equity = float(getattr(acct, "equity", 0.0) or 0.0)
        except Exception as e:
            return [f"account_read_failed:{e}"]
        if equity <= 0:
            return ["equity:zero_or_negative"]
        # Review C9 — PAPER rows only (one DB across modes).
        try:
            rows = list(await self.trades.list_open(source="PAPER"))
        except Exception as e:
            return [f"own_book_read_failed:{e}"]
        # P.91 Batch 5 — purge untracked orders the reconciler has adopted.
        self._prune_untracked(rows)
        fails: list[str] = []
        max_pos = PAPER_MAX_POSITION_VALUE_PCT * equity
        if new_value > max_pos:
            fails.append(
                f"position_value:{new_value:.0f}>cap:{max_pos:.0f}"
            )
        # Review C1 — `rows` already carries every same-tick submit that
        # persisted; only UNTRACKED (persist-failed) submits are added.
        effective_open = len(rows) + self._live_pending_opens
        if effective_open >= MAX_CONCURRENT_POSITIONS:
            fails.append(
                f"concurrent:{effective_open}>=cap:{MAX_CONCURRENT_POSITIONS}"
            )
        own_notional = sum(
            abs(
                int(getattr(r, "qty", 0) or 0)
                * float(getattr(r, "entry_price", 0.0) or 0.0)
            )
            for r in rows
        )
        exposure = own_notional + self._untracked_pending_value + new_value
        max_exposure = PAPER_MAX_EXPOSURE_RATIO * equity
        if exposure > max_exposure:
            fails.append(f"exposure:{exposure:.0f}>cap:{max_exposure:.0f}")
        return fails or None

    def reset_tick_pending(self) -> None:
        """P.62 — clear the SAME-TICK pending value. The orchestrator calls
        this once at the start of each tick; without it that counter would
        leak upward and permanently starve LIVE entries.

        P.91 Batch 5 — the UNTRACKED counters are no longer zeroed here.
        They are recomputed from the durable `_untracked_orders` record
        (which the gates prune on evidence), so a broker-accepted order with
        no book row keeps counting against the concurrent / exposure / PDT
        caps until it actually shows up — not for one tick."""
        self._live_pending_value = 0.0  # P.62.E2
        self._sync_untracked_counters()

    # ── P.91 Batch 5 — durable untracked-order accounting ──────────────
    #: How long an untracked broker order keeps counting against the gates
    #: with no book row. The reconciler adopts within ~30s; a full 15 min is
    #: generous cover for a slow/failed pass while still guaranteeing a
    #: rejected order can never starve entries permanently.
    UNTRACKED_TTL_S: float = 900.0

    def _sync_untracked_counters(self) -> None:
        """Recompute the gate-facing counters from the durable record."""
        self._live_pending_opens = len(self._untracked_orders)
        self._untracked_pending_value = sum(
            float(e.get("notional", 0.0) or 0.0)
            for e in self._untracked_orders.values()
        )

    def _note_untracked_order(
        self, order_id: str, symbol: str, notional: float
    ) -> None:
        """Record a broker-accepted order whose OPEN row failed to persist."""
        import time as _time

        self._untracked_orders[str(order_id)] = {
            "symbol": symbol,
            "notional": abs(float(notional or 0.0)),
            # P.100 verification V03 — wall clock, so a persisted entry's age
            # still means something in the next process.
            "at": _time.time(),
        }
        self._sync_untracked_counters()
        self._schedule_persist_guards()

    def untracked_symbols(self) -> set[str]:
        """P.100 review C21 — symbols with a broker order this book cannot see
        yet (a persist failure, or a submit whose outcome is unknown). The
        orchestrator refuses a new entry on them: until the reconciler adopts
        the order or the TTL expires, a second entry could double the
        position."""
        return {
            str(e.get("symbol"))
            for e in self._untracked_orders.values()
            if e.get("symbol")
        }

    async def _entry_guards_block(self, plan: Any) -> str | None:
        """P.101 review 8 — the entry-side twin of review 7 C1.

        The untracked-order records are stored with the close guards. After
        a failed boot read they were missing from memory: `untracked_symbols()`
        was empty, the counters built from it were 0, and nothing on the
        entry path read the store again. A second entry could then go out on
        a symbol whose first order the broker holds and the book cannot see,
        which is what V03 persists the record to prevent. `_submit_inner`
        re-reads the store before its gates. This refuses the entry while
        that read still has not succeeded, and refuses a symbol with a
        recorded untracked order (the orchestrator checks that too, but
        before the read)."""
        sym = str(getattr(plan, "symbol", "") or "")
        if self._guards_key() is not None and not self._guards_loaded:
            log.error(
                "paper.entry_refused_guards_unread",
                symbol=sym,
                note="the stored executor guards could not be read - entry refused; retried on the next submit",
            )
            await self._audit_guards_unread(
                "_entry_guards_unread_audit_day",
                "ENTRY_GUARDS_UNREADABLE",
                {
                    "mode": self.mode,
                    "symbol": sym,
                    "note": (
                        "new entries are refused until the saved executor "
                        "guards can be read; a broker order the book cannot "
                        "see may already be working on a symbol"
                    ),
                },
            )
            return "guards_unread"
        if sym and sym in self.untracked_symbols():
            log.warning(
                "paper.entry_refused_untracked_symbol",
                symbol=sym,
                note="a broker order on this symbol has no book row yet",
            )
            return "untracked_order_on_symbol"
        return None

    def _prune_untracked(self, rows: Any) -> None:
        """Drop untracked ids that now have a book row, or that have aged
        past the TTL. Called from the gates, which already hold `rows` — no
        extra query. Never raises: a bad row shape must not break a gate."""
        if not self._untracked_orders:
            return
        import time as _time

        try:
            seen = {
                str(getattr(r, "alpaca_order_id", "") or "")
                for r in (rows or [])
            }
        except Exception:  # noqa: BLE001
            seen = set()
        now = _time.time()
        before = len(self._untracked_orders)
        for oid in list(self._untracked_orders):
            entry = self._untracked_orders[oid]
            if oid in seen:
                del self._untracked_orders[oid]
                log.info(
                    "paper.untracked_order_adopted",
                    order_id=oid,
                    symbol=entry.get("symbol"),
                )
                continue
            if now - float(entry.get("at", now)) > self.UNTRACKED_TTL_S:
                del self._untracked_orders[oid]
                log.warning(
                    "paper.untracked_order_expired",
                    order_id=oid,
                    symbol=entry.get("symbol"),
                    ttl_s=self.UNTRACKED_TTL_S,
                    note=(
                        "no book row appeared — assuming the broker order "
                        "never became a position; it no longer counts "
                        "against the entry gates"
                    ),
                )
        self._sync_untracked_counters()
        if len(self._untracked_orders) != before:
            self._schedule_persist_guards()

    # ── P.100 verification V03 — durable real-money guards ──────────────

    def _guards_key(self) -> str | None:
        mode = str(self.mode or "").upper()
        if mode not in ("PAPER", "LIVE") or self._engine_state_repo is None:
            return None
        return f"executor_guards:{mode}"

    def _guards_snapshot(self) -> dict[str, Any]:
        return {
            "close_unverified": {
                str(tid): at.isoformat() for tid, at in self._close_unverified.items()
            },
            "close_unverified_meta": {
                str(tid): [
                    {
                        "qty": e.get("qty"),
                        "order_id": e.get("order_id"),
                        "at": e.get("at"),
                        "symbol": e.get("symbol"),
                    }
                    for e in entries
                ]
                for tid, entries in self._close_unverified_meta.items()
                if tid in self._close_unverified and entries
            },
            "settled_close_ids": dict(self._settled_close_ids),
            "untracked": {
                str(oid): {
                    "symbol": e.get("symbol"),
                    "notional": float(e.get("notional", 0.0) or 0.0),
                    "at": float(e.get("at", 0.0) or 0.0),
                }
                for oid, e in self._untracked_orders.items()
            },
        }

    async def _persist_guards(self) -> None:
        key = self._guards_key()
        if key is None:
            return
        if not self._guards_loaded:
            # P.101 review 6 — the stored value is replaced whole. Writing
            # memory before the stored guards were read erased every guard
            # the previous process left (a close whose outcome is unknown),
            # and the next sweep re-sent it. Read (merge) first; if that
            # still fails, write nothing.
            await self.hydrate_guards()
            if not self._guards_loaded:
                log.warning(
                    "paper.guards_persist_skipped_unloaded",
                    note="the stored guards could not be read - not overwriting them",
                )
                return
        try:
            await self._engine_state_repo.set(key, self._guards_snapshot())
        except Exception as e:  # noqa: BLE001
            log.warning("paper.guards_persist_err", err=str(e))

    def _schedule_persist_guards(self) -> None:
        """Best-effort write from sync code paths. Never raises."""
        if self._guards_key() is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._persist_guards())
        self._guard_persist_tasks.add(task)
        task.add_done_callback(self._guard_persist_tasks.discard)

    async def hydrate_guards(self) -> None:
        """Merge the persisted guards into memory once per process. A read
        failure leaves memory as it is (and is retried on the next call).

        P.101 review 7 — until a read succeeds, close() sends nothing and
        close_guard_verdict refuses: an empty memory is not proof that the
        store holds no guard for the row. (P.101 review 8 — close() of a
        never-filled entry still cancels the entry; it sends no sell.)"""
        if self._guards_loaded:
            return
        key = self._guards_key()
        if key is None:
            self._guards_loaded = True
            return
        try:
            stored = await self._engine_state_repo.get(key)
        except Exception as e:  # noqa: BLE001
            log.warning("paper.guards_read_err", err=str(e))
            return
        self._guards_loaded = True
        if not isinstance(stored, dict):
            return
        for tid, iso in (stored.get("close_unverified") or {}).items():
            try:
                at = datetime.fromisoformat(str(iso))
                if at.tzinfo is None:
                    at = at.replace(tzinfo=UTC)
                if int(tid) in self._guards_dropped_unloaded:
                    continue  # settled in this process before the read
                self._close_unverified.setdefault(int(tid), at)
            except (TypeError, ValueError):
                continue
        for oid, owner in (stored.get("settled_close_ids") or {}).items():
            try:
                self._settled_close_ids.setdefault(str(oid), int(owner))
            except (TypeError, ValueError):
                continue
        for tid, entries in (stored.get("close_unverified_meta") or {}).items():
            try:
                itid = int(tid)
            except (TypeError, ValueError):
                continue
            if itid not in self._close_unverified or not isinstance(entries, list):
                continue
            if itid in self._guards_dropped_unloaded:
                continue
            for e in entries:
                if isinstance(e, dict):
                    self._record_close_meta(
                        itid, e.get("qty"), e.get("order_id"),
                        at=e.get("at"), symbol=e.get("symbol"), stamp_now=False,
                    )
        self._guards_dropped_unloaded.clear()
        for oid, e in (stored.get("untracked") or {}).items():
            if not isinstance(e, dict) or str(oid) in self._untracked_orders:
                continue
            self._untracked_orders[str(oid)] = {
                "symbol": e.get("symbol"),
                "notional": float(e.get("notional", 0.0) or 0.0),
                "at": float(e.get("at", 0.0) or 0.0),
            }
        self._sync_untracked_counters()
        if self._close_unverified or self._untracked_orders:
            log.warning(
                "paper.guards_restored",
                close_unverified=sorted(self._close_unverified),
                untracked=len(self._untracked_orders),
            )

    def note_close_in_flight(
        self, trade_id: int, qty: Any = None, order_id: Any = None,
        symbol: Any = None,
    ) -> None:
        """P.100 verification K1 — another component (the kill switch) sent,
        or tried to send, a close for this row. The executor must not send a
        second one on its own schedule: the max-hold / EOD sweeps keep running
        while killed, and a row whose close filled can stay OPEN when other
        shares keep the symbol's position alive.

        P.101 review 5 — ``qty`` is the qty the close was sent for and
        ``order_id`` the broker's id for it, when known. The guard settles on
        them instead of on the row's current qty."""
        try:
            tid = int(trade_id)
        except (TypeError, ValueError):
            return
        if tid <= 0:
            return
        self._close_unverified.setdefault(tid, datetime.now(UTC))
        self._record_close_meta(tid, qty, order_id, symbol=symbol)
        self._schedule_persist_guards()

    #: At most this many closes are remembered per guarded trade.
    CLOSE_META_MAX: int = 20

    #: At most this many settled close ids are remembered.
    SETTLED_CLOSE_IDS_MAX: int = 500

    def _record_close_meta(
        self, tid: int, qty: Any, order_id: Any, *, at: Any = None,
        symbol: Any = None, stamp_now: bool = True,
    ) -> None:
        try:
            q = int(qty) if qty is not None else None
        except (TypeError, ValueError):
            q = None
        if q is not None and q <= 0:
            q = None
        oid = str(order_id) if order_id not in (None, "") else None
        sym = str(symbol) if symbol not in (None, "") else None
        # P.101 review 6 — when the close was recorded: a close that landed
        # was sent around then, so the lookup only matches orders near it.
        if isinstance(at, str) and at:
            stamp: str | None = at
        else:
            stamp = datetime.now(UTC).isoformat() if stamp_now else None
        entries = self._close_unverified_meta.setdefault(tid, [])
        if oid is not None:
            if any(e.get("order_id") == oid for e in entries):
                return
            for e in entries:
                # The same close, first recorded before its answer arrived.
                if e.get("order_id") is None and e.get("qty") == q:
                    e["order_id"] = oid
                    if sym and not e.get("symbol"):
                        e["symbol"] = sym
                    return
        elif any(e.get("order_id") is None and e.get("qty") == q for e in entries):
            return
        if len(entries) >= self.CLOSE_META_MAX:
            log.warning("paper.close_meta_capped", trade_id=tid, kept=len(entries))
            return
        entries.append({"qty": q, "order_id": oid, "at": stamp, "symbol": sym})

    def _drop_guard(self, tid: int) -> bool:
        for e in self._close_unverified_meta.pop(tid, None) or []:
            if e.get("order_id"):
                self._settled_close_ids[str(e["order_id"])] = int(tid)
        while len(self._settled_close_ids) > self.SETTLED_CLOSE_IDS_MAX:
            self._settled_close_ids.pop(next(iter(self._settled_close_ids)))
        if not self._guards_loaded:
            self._guards_dropped_unloaded.add(int(tid))
        return self._close_unverified.pop(tid, None) is not None

    def _on_late_close(self, symbol: Any, order_id: Any, qty: Any = None) -> None:
        """P.101 review 6 — a close the broker client had given up on came
        back with its order id. Attach it to the one guarded close it can
        be (same symbol and qty, no id yet), so the guard reads that order
        instead of matching the order list on symbol, side and qty."""
        oid = str(order_id or "").strip()
        sym = str(symbol or "").strip()
        if not oid or not sym or not self._records_closes():
            return
        try:
            q = int(float(qty)) if qty not in (None, "") else None
        except (TypeError, ValueError):
            q = None
        hits: list[dict[str, Any]] = []
        for tid, entries in self._close_unverified_meta.items():
            if tid not in self._close_unverified:
                continue
            for e in entries:
                if e.get("order_id") == oid:
                    return  # already known
                if (
                    e.get("order_id") is None
                    and e.get("symbol") == sym
                    and (q is None or e.get("qty") in (None, q))
                ):
                    hits.append(e)
        if len(hits) != 1:
            if hits:
                log.warning(
                    "paper.late_close_id_ambiguous", symbol=sym, order_id=oid,
                    candidates=len(hits),
                )
            return
        hits[0]["order_id"] = oid
        log.warning("paper.close_guard_late_id_attached", symbol=sym, order_id=oid)
        self._schedule_persist_guards()

    def close_in_flight(self, trade_id: Any) -> bool:
        """True while close() for this trade is running."""
        try:
            return int(trade_id) in self._closing
        except (TypeError, ValueError):
            return False

    def try_claim_close(self, trade_id: Any) -> bool:
        """P.101 review 5 — claim the right to close this trade. False when
        a close of it is already running (here or in the kill switch). A
        trade without a usable id cannot be claimed and is not refused."""
        try:
            tid = int(trade_id)
        except (TypeError, ValueError):
            return True
        if tid in self._closing:
            return False
        self._closing.add(tid)
        return True

    def release_close(self, trade_id: Any) -> None:
        try:
            self._closing.discard(int(trade_id))
        except (TypeError, ValueError):
            pass

    LIVE_COUNTERS_KEY = "live_daily_counters"

    def _roll_live_day(self) -> None:
        """Reset the LIVE daily aggregates when the ET trading date rolls."""
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo

        today = _dt.now(ZoneInfo("America/New_York")).date()
        if self._live_day != today:
            self._live_day = today
            self._live_trades_today = 0
            self._live_risk_today = 0.0

    async def _ensure_live_day_locked(self) -> None:
        """The ACQUIRES-NOTHING variant. The caller must already hold
        `_live_counters_lock`.

        P.95 A1 — this split is the deadlock fix. `submit()` holds the lock
        across the whole gate→broker→increment span (so two proposals can't
        both pass at count 9 against a cap of 10), and the gate then called
        `_ensure_live_day()`, which tried to take the SAME non-reentrant
        `asyncio.Lock` from the SAME task. On the first LIVE order of the
        process — `_live_counters_loaded` False, `engine_state_repo` wired,
        which is exactly production — that is an unbreakable deadlock, and
        because the release lives in `submit()`'s `finally` the lock was
        also leaked, wedging every later LIVE submit. The tick that awaited
        it never returned, so `_run_exit_management()` (top of the
        orchestrator tick) stopped for the life of the process: no max-hold
        sweep, no 15:55 EOD flatten, no exception to catch, every health
        indicator green.

        Mirrors the naming of `_hydrate_live_counters_locked` already in
        this file: `_locked` means "assumes the lock is held".
        """
        self._roll_live_day()
        if self._live_counters_loaded or self._engine_state_repo is None:
            # Nothing to protect: rolling the ET day is pure in-memory
            # arithmetic. Guarding here instead would break the six tests
            # that legitimately call `_live_ceilings_block` directly with
            # no state repo.
            return
        if not self._live_counters_lock.locked():
            # Guard the INVARIANT (hydrate-once under mutual exclusion),
            # not the function. `asyncio.Lock` exposes no owner, so this
            # proves SOMEONE holds it, not that WE do — but it catches the
            # call-from-nowhere mistake, which is the one that
            # reintroduces the deadlock. RuntimeError, not assert: asserts
            # vanish under `-O`, and this guards real money.
            raise RuntimeError(
                "_ensure_live_day_locked() requires _live_counters_lock to be "
                "held; call _ensure_live_day() outside the submit span"
            )
        await self._hydrate_live_counters_locked()

    async def _ensure_live_day(self) -> None:
        """P.91 Batch 7 — roll the ET day AND, on the first call of the
        process, adopt any counters already persisted for TODAY. A restart
        mid-session must not hand the account a fresh set of daily caps.
        Counters persisted for a PRIOR date are ignored (a new day is
        genuinely a fresh count). Best-effort: a storage failure leaves the
        in-memory counters authoritative for this process — the same
        behaviour as before this fix, never worse.

        P.95 A1 — the lock-ACQUIRING wrapper, for callers OUTSIDE the
        submit span. Anything already holding `_live_counters_lock` must
        call `_ensure_live_day_locked()` instead; a structural test
        (`test_live_submit_deadlock.py`) fails the build if the submit path
        ever calls this one again.
        """
        self._roll_live_day()
        if self._live_counters_loaded or self._engine_state_repo is None:
            return
        async with self._live_counters_lock:
            # Re-check inside the lock: a concurrent proposal may have
            # completed the restore while we waited.
            if self._live_counters_loaded:
                return
            await self._hydrate_live_counters_locked()

    def _live_counters_lock_timeout_s(self) -> float:
        """How long a LIVE submit waits for the daily-counter lock.

        Generous by design: the legitimate holder does a quote fetch, a
        broker round-trip and a DB insert. This is a WEDGE detector, not
        a latency budget. Env-overridable so an operator on a slow link
        can widen it without a rebuild.
        """
        import os

        try:
            v = float(os.getenv("TRA_LIVE_COUNTER_LOCK_TIMEOUT_S", "") or 30.0)
        except (TypeError, ValueError):
            v = 30.0
        return max(5.0, v)

    async def _audit_live_lock_timeout(self, plan) -> None:
        """CRITICAL audit — a wedged counter lock halts ALL LIVE entries,
        so it must reach the operator off-dashboard. Routed through the
        existing best-effort `_audit` helper (an alerting failure must
        never break the submit path)."""
        await self._audit(
            "LIVE_COUNTER_LOCK_TIMEOUT",
            {
                "symbol": getattr(plan, "symbol", None),
                "waited_s": self._live_counters_lock_timeout_s(),
                "detail": (
                    "a prior LIVE submit still holds the daily-counter "
                    "lock - a broker call may be hung; all LIVE entries "
                    "are refused until it returns"
                ),
            },
        )

    async def _hydrate_live_counters_locked(self) -> None:
        try:
            stored = await self._engine_state_repo.get(self.LIVE_COUNTERS_KEY)
        except Exception as e:  # noqa: BLE001
            # P.100 P0.4 — FAIL CLOSED. This used to set
            # `_live_counters_loaded = True` ("one attempt, success or
            # not"), so a single DB read error priced the LIVE daily caps
            # against ZERO for the rest of the process: a fresh
            # max_daily_dollar_risk allowance and a fresh trade count, on a
            # day that had already spent them. Staying UNLOADED makes the
            # gate refuse (and retry the hydrate on the next call, so a
            # transient blip costs seconds, not the session).
            log.warning("paper.live_counters_read_err", err=str(e))
            self._live_counters_err = type(e).__name__
            return
        # Set the flag only now — before the await it let a concurrent
        # proposal skip the restore and read zeroed caps.
        self._live_counters_loaded = True
        self._live_counters_err = None
        if not isinstance(stored, dict):
            return
        if str(stored.get("date") or "") != str(self._live_day):
            return  # a different trading day — start clean
        try:
            self._live_trades_today = max(
                self._live_trades_today, int(stored.get("trades") or 0)
            )
            self._live_risk_today = max(
                self._live_risk_today, float(stored.get("risk") or 0.0)
            )
        except (TypeError, ValueError):
            return
        log.info(
            "paper.live_counters_restored",
            date=str(self._live_day),
            trades=self._live_trades_today,
            risk=round(self._live_risk_today, 2),
        )

    async def _live_counters_block(self) -> str | None:
        """P.100 P0.4 — refuse a LIVE entry while the daily counters are
        UNKNOWN.

        The counters back `max_daily_dollar_risk` and `max_trades_per_day`.
        With an unreadable store we cannot tell a fresh day from one that
        has already spent its budget, and the old behaviour resolved that
        in the dangerous direction. Mirrors the PDT `count_unavailable`
        decision already in this file: a missed entry is the cheap error.

        Only active when an engine-state repo is wired — an executor built
        without one never had persisted counters to lose.
        """
        if self._engine_state_repo is None:
            return None
        async with self._live_counters_lock:
            await self._ensure_live_day_locked()
            if self._live_counters_loaded:
                return None
        return await self._note_counters_unavailable()

    async def _note_counters_unavailable(self) -> str:
        """The refusal reason, audited CRITICAL once per ET day so a
        permanent halt can never be quiet. Caller may or may not hold
        `_live_counters_lock` — this touches neither it nor the counters."""
        err = self._live_counters_err or "unknown"
        day = str(self._live_day)
        if self._live_counters_audit_day != day:
            self._live_counters_audit_day = day
            await self._audit(
                "LIVE_DAILY_COUNTERS_UNAVAILABLE",
                {
                    "date": day,
                    "error": err,
                    "detail": (
                        "the persisted LIVE daily counters could not be "
                        "read, so today's risk/trade budget is unknown - "
                        "every LIVE entry is refused until it recovers"
                    ),
                },
            )
        return f"daily_counters_unavailable({err})"

    async def _true_up_live_risk(
        self,
        order_id: Any,
        fill_price: float,
        fill_qty: int | None = None,
        order_filled_qty: int | None = None,
        *,
        cumulative: bool = False,
        terminal: bool = False,
    ) -> None:
        """P.100 C7 — correct today's LIVE risk total to the ACTUAL fill.

        P.100 verification V04 — the reconciler's REST fill recovery is a
        fill authority on this platform (the trade-updates stream never
        connected before P.102, and a live one can still miss events), so it
        calls this too:
          * `cumulative=True` — `fill_qty` is the order's TOTAL filled qty at
            the blended `fill_price` (replaces, never adds to, any stream
            partials already aggregated).
          * `terminal=True` — the order has ENDED (canceled/expired after a
            partial); the filled shares are all the risk that was taken.

        The gate and the counter both price a worst-case entry, which is the
        right call at decision time and an over-count afterwards: a day of
        good fills would otherwise exhaust the daily risk budget early on
        risk that was never taken. Runs under the counter lock (the counter
        is shared with the submit path); best-effort — a failure here can
        only leave the conservative figure in place.
        """
        oid = str(order_id or "")
        booked = self._live_risk_booked.get(oid)
        if booked is None or self.mode != "LIVE":
            return
        prior, qty, stop = booked[0], booked[1], booked[2]
        booked_day = booked[3] if len(booked) > 3 else self._live_day
        # P.100 review C08 — keep the conservative booking until the order is
        # FULLY filled, then true up against the BLENDED price. Truing up on
        # the first partial priced the whole qty at that one (usually best)
        # fill and let the worse later fills go unrecorded.
        try:
            fq = int(fill_qty) if fill_qty is not None else int(qty)
            px = float(fill_price)
        except (TypeError, ValueError):
            return
        if cumulative:
            agg_qty, agg_notional = max(0, fq), max(0, fq) * px
        else:
            agg_qty, agg_notional = self._live_risk_fills.get(oid, (0, 0.0))
            agg_qty += max(0, fq)
            agg_notional += max(0, fq) * px
        self._live_risk_fills[oid] = (agg_qty, agg_notional)
        filled = int(order_filled_qty) if order_filled_qty is not None else agg_qty
        if agg_qty <= 0 or (filled < int(qty) and not terminal):
            return
        self._live_risk_booked.pop(oid, None)
        self._live_risk_fills.pop(oid, None)
        avg = agg_notional / agg_qty
        risk_qty = min(int(qty), agg_qty) if terminal else int(qty)
        try:
            actual = abs(risk_qty * (float(avg) - float(stop)))
        except (TypeError, ValueError):
            return
        try:
            await asyncio.wait_for(
                self._live_counters_lock.acquire(),
                timeout=self._live_counters_lock_timeout_s(),
            )
        except (TimeoutError, asyncio.TimeoutError):
            log.warning("paper.live_risk_trueup_lock_timeout", order=oid)
            return
        try:
            self._roll_live_day()
            if booked_day != self._live_day:
                # P.100 review C24 — booked against an earlier ET day whose
                # counter has already reset. The risk went live TODAY, so it
                # counts in full; subtracting the stale booking would
                # under-record today's budget.
                self._live_risk_today += actual
            else:
                self._live_risk_today = max(
                    0.0, self._live_risk_today - prior + actual
                )
            await self._persist_live_counters()
        finally:
            with contextlib.suppress(RuntimeError):
                self._live_counters_lock.release()
        log.info(
            "paper.live_risk_trued_up",
            order=oid,
            booked=round(prior, 2),
            actual=round(actual, 2),
        )

    async def _persist_live_counters(self) -> None:
        if self._engine_state_repo is None:
            return
        try:
            await self._engine_state_repo.set(
                self.LIVE_COUNTERS_KEY,
                {
                    "date": str(self._live_day),
                    "trades": int(self._live_trades_today),
                    "risk": round(float(self._live_risk_today), 4),
                },
            )
        except Exception as e:  # noqa: BLE001
            log.warning("paper.live_counters_persist_err", err=str(e))

    @staticmethod
    def _horizon_crosses_close(
        max_hold_seconds: int,
        *,
        now_et: datetime | None = None,
        next_close_et: datetime | None = None,
    ) -> bool:
        """P.90 — does a hold of `max_hold_seconds` starting NOW survive
        past today's close? (Off-hours entries trivially do.)

        P.90 review — `next_close_et` (the broker clock's REAL next close,
        threaded from the orchestrator) wins when it falls on today's ET
        date: on an early-close day (13:00 ET — Jul 3, day after
        Thanksgiving, Christmas Eve) the hardcoded 16:00 classified a
        real-close-crossing hold as intraday, its day-TIF legs died at
        the actual 13:00 close, and the position rode the holiday gap
        with no stop — the exact LUNR class A1 was built to eliminate.
        Absent/stale clock → the hardcoded 16:00 fallback."""
        if max_hold_seconds <= 0:
            return False
        try:
            from zoneinfo import ZoneInfo

            now = now_et or datetime.now(ZoneInfo("America/New_York"))
            close_et = next_close_et
            if close_et is None or close_et.date() != now.date():
                close_et = now.replace(
                    hour=16, minute=0, second=0, microsecond=0
                )
            if now >= close_et:
                return True  # entered after the close — any hold crosses
            seconds_to_close = (close_et - now).total_seconds()
            return max_hold_seconds > seconds_to_close
        except Exception:
            return True  # fail toward protection (GTC legs)

    def _next_close_et(self) -> datetime | None:
        """The broker clock's next close (set by the orchestrator each
        tick via `next_close_utc`), converted to ET. None when unset."""
        try:
            nc = getattr(self, "next_close_utc", None)
            if nc is None:
                return None
            from zoneinfo import ZoneInfo

            if nc.tzinfo is None:
                nc = nc.replace(tzinfo=UTC)
            return nc.astimezone(ZoneInfo("America/New_York"))
        except Exception:
            return None

    async def _entry_order_type(
        self, plan: OrderPlan, levels: Any
    ) -> tuple[str, float | None, str | None]:
        """`_entry_order_decision` without the fallback cause (the original
        three-field contract)."""
        # Called as `PaperExecutor._entry_order_decision(self, ...)` so a stub
        # `self` (the unit tests drive this method unbound) keeps working.
        entry_type, limit, skip_reason, _fallback = await PaperExecutor._entry_order_decision(
            self, plan, levels
        )
        return entry_type, limit, skip_reason

    async def _entry_order_decision(
        self, plan: OrderPlan, levels: Any
    ) -> tuple[str, float | None, str | None, str | None]:
        """P.70.B — choose the entry order type for THIS submit.

        P.100 verification V07 — also returns WHY a market fallback was
        chosen (`no_quote`, `stale_quote`, `bad_touch`, `bad_limit`,
        `bracket_crossed`), so a LIVE refusal names the real cause. A limit
        that would cross the order's own target used to be logged as "no
        fresh quote", sending the operator after a feed problem that did not
        exist.

        Returns ``(entry_type, limit_price, skip_reason)``:
          * DEMO / unknown mode → ``("market", None, None)`` (unchanged).
          * PAPER / LIVE with a fresh quote → a marketable LIMIT through the
            far touch (caps the fill), unless the live spread is blown out
            (``skip_reason`` set → the caller drops the entry).
          * No usable quote, or a marketable price that would invalidate the
            bracket → ``("market", None, None)`` (safe fallback; never blocks
            a trade on a quote miss).
        """
        if self.mode not in ("PAPER", "LIVE"):
            return "market", None, None, None
        try:
            q = await self.alpaca.get_quote(plan.symbol)
        except Exception:
            q = None
        if q is None:
            return "market", None, None, "no_quote"
        if not q.is_fresh():
            return "market", None, None, "stale_quote"
        spread = q.spread_bps
        if spread > MAX_ENTRY_SPREAD_BPS:
            return (
                "market",
                None,
                f"wide_spread:{spread:.0f}bps>{MAX_ENTRY_SPREAD_BPS:.0f}",
                None,
            )
        side = (plan.side or "").upper()
        touch = q.ask if side == "BUY" else q.bid
        if touch is None or touch <= 0:
            return "market", None, None, "bad_touch"
        offset = max(
            touch * (MARKETABLE_LIMIT_BUFFER_BPS / 10_000.0),
            MARKETABLE_LIMIT_MIN_OFFSET,
        )
        limit = round_price(touch + offset if side == "BUY" else touch - offset)
        if limit is None or limit <= 0:
            return "market", None, None, "bad_limit"
        # The limit becomes the bracket's base_price, so the protective legs
        # must still bracket it (stop < base < target for a long; inverted for
        # a short). A stale plan vs a moved quote could violate that → fall
        # back to market rather than ship an Alpaca-rejecting bracket.
        if (side == "BUY" and not (levels.stop < limit < levels.target)) or (
            side == "SELL" and not (levels.target < limit < levels.stop)
        ):
            log.info(
                "paper.entry_limit_crosses_bracket",
                symbol=plan.symbol,
                side=side,
                touch=touch,
                limit=limit,
                stop=levels.stop,
                target=levels.target,
            )
            return "market", None, None, "bracket_crossed"
        return "limit", limit, None, None

    async def submit(
        self,
        plan: OrderPlan,
        *,
        signal_score: float,
        signal_tags: Iterable[str],
        regime: str | None = None,
    ) -> SubmitResult | None:
        """Thin wrapper that guarantees the LIVE daily-counter lock is
        released on EVERY exit path — the four early `return None` blocks
        between the cap check and the increment, and any exception.

        P.91 Batch 7 second-pass review. The held-flag is a per-call local
        (passed as a mutable list) rather than instance state: two concurrent
        submits share `self`, so an instance flag would let the waiting call
        clear the holder's flag and strand the lock forever.
        """
        _held: list[bool] = []
        try:
            return await self._submit_inner(
                plan,
                signal_score=signal_score,
                signal_tags=signal_tags,
                regime=regime,
                _held=_held,
            )
        finally:
            if _held:
                with contextlib.suppress(RuntimeError):
                    self._live_counters_lock.release()

    async def _submit_inner(
        self,
        plan: OrderPlan,
        *,
        signal_score: float,
        signal_tags: Iterable[str],
        regime: str | None = None,
        _held: list[bool] | None = None,
    ) -> SubmitResult | None:
        if _held is None:
            _held = []
        self.last_block_reasons = []
        # P.101 review 8 — read the stored untracked-order records BEFORE the
        # gates below count them (the concurrent, exposure and PDT caps use
        # the counters built from them). Once a read has succeeded this is a
        # no-op. If the read still fails, the entry is refused after the
        # ceilings (`_entry_guards_block`).
        if self.mode in ("LIVE", "PAPER"):
            await self.hydrate_guards()
        # P.90 A1 / P.91 — classify the plan's horizon ONCE: it picks the
        # bracket TIF below (day vs GTC) AND scopes the LIVE PDT headroom
        # check (intraday plans only — the same signal, so the two can't
        # disagree).
        _crosses_close = self._horizon_crosses_close(
            int(plan.max_hold_seconds or 0),
            next_close_et=self._next_close_et(),
        )
        # P.58 — guarantee the protective legs sit on the valid side of
        # entry with broker-valid precision BEFORE the order reaches
        # Alpaca. This is the single fix for the ~50 rejects/day
        # (error 42210000) — wrong-side stops on >=$1 names + 2-dp rounding
        # crossing the $0.01 margin on sub-$1 names. A repair is logged so
        # the upstream strategy bug stays visible.
        #
        # P.95 A4 — HOISTED above the risk gates. It used to run after
        # them, so `_live_ceilings_block` priced `proposed_dollar_risk` on
        # the RAW `plan.stop_price` while the broker received the repaired
        # one: a BUY at $50.00 with a wrong-side $50.05 stop showed the
        # gate $0.05/share against a real $1.25/share, a 25x understatement
        # that also compounded into the persisted daily counter. The
        # function is pure, so hoisting has no ordering side effects.
        # (`_entry_order_type` deliberately stays BELOW the gates — it does
        # a quote round-trip.)
        levels = enforce_bracket_sides(
            plan.side,
            plan.entry_price,
            plan.stop_price,
            plan.target_price,
            stop_limit=plan.stop_limit_price,
        )
        if levels.repaired:
            log.warning(
                "paper.bracket_repaired",
                symbol=plan.symbol,
                side=plan.side,
                entry=plan.entry_price,
                repaired=levels.repaired,
                orig_stop=plan.stop_price,
                orig_target=plan.target_price,
                new_stop=levels.stop,
                new_target=levels.target,
                tags=list(signal_tags),
            )
        # P.91 — EVERY real-money order passes the ONE LiveTradingLock
        # evaluator (all seven gates: enabled, verified live key, armed for
        # today, quiz, no kill flag, account usable). The report is cached
        # ≤30 s so this costs nothing per tick; an evaluation exception or a
        # missing lock FAILS CLOSED. This is what makes "seven gates on every
        # real-money order" TRUE in every path — boot-in-LIVE, the 2h
        # keep-alive relaunch, and the runtime mode switch alike (the old
        # kill-flag-only re-check below covered a single gate and failed
        # OPEN on a read error).
        if self.mode == "LIVE":
            lock = self._live_lock
            if lock is None:
                self.last_block_reasons = ["live_lock_unwired"]
                log.error(
                    "paper.live_submit_blocked_no_lock",
                    symbol=plan.symbol,
                    qty=plan.qty,
                )
                return None
            try:
                report = await lock.report_cached()
                blockers = list(report.order_blockers())
                # A whole-evaluation failure (report_cached fails closed
                # with EVERY gate red) is reported as the error, not as six
                # unrelated gate labels. Review C10 — the mid-evaluation
                # invalidate fail-closed reason is one of those too.
                # P.105 review (critic) — `live_enabled_check_err(...)` joins
                # them. Gate 1 fails closed when the persisted LIVE toggle
                # cannot be READ, and `order_blockers()` returns gate LABELS
                # only, so the refusal was recorded as "LIVE trading enabled
                # (in-app toggle)" — indistinguishable from the operator
                # never having enabled it. The order is refused either way;
                # this is about the reason the operator is handed afterwards.
                _eval_errs = [
                    f for f in getattr(report, "failed", [])
                    if str(f).startswith(
                        (
                            "lock_evaluate_error(",
                            "lock_state_changed_mid_evaluation",
                            "live_enabled_check_err(",
                        )
                    )
                ]
                if _eval_errs:
                    blockers = _eval_errs
            except Exception as e:  # noqa: BLE001 — fail CLOSED
                blockers = [f"live_lock_error({type(e).__name__})"]
            if blockers:
                self.last_block_reasons = [f"live_lock:{b}" for b in blockers]
                log.error(
                    "paper.live_submit_blocked_lock",
                    symbol=plan.symbol,
                    qty=plan.qty,
                    blockers=blockers,
                )
                return None

            # P.60.F — terminal ceilings/equity/bracket gate for LIVE. Runs
            # the same `check_live_ceilings` the (previously-uncalled)
            # `live_pre_flight` uses, plus equity + bracket sanity, against
            # the live broker account. Fails SAFE: a broker-read error blocks
            # the order rather than letting it bypass the caps.
            # P.91 — venue assertion + account-blocked + own-book count +
            # PDT headroom (intraday) + equity-relative caps.
            # P.91 Batch 7 second-pass review — hold the daily-counter lock
            # from the cap CHECK through the increment below. Strategy ticks
            # run under asyncio.gather, so without it two proposals could
            # both read "9 trades today" during the broker round-trip and
            # both submit against a cap of 10. Released in the finally at the
            # end of submit().
            # P.95 review (HIGH) — BOUNDED acquire. A1 fixed the same-task
            # re-acquire deadlock; this closes the cross-task leak. The
            # held span covers `alpaca.submit_bracket`, which is
            # `asyncio.to_thread(self._trading.submit_order, ...)`, and
            # alpaca-py passes NO timeout to `requests` — so a half-open
            # socket (VPN drop, laptop sleep/wake, proxy black-hole) blocks
            # that thread indefinitely and the lock is never released.
            # Every later LIVE submit then parked forever on a bare
            # `acquire()`: no exception, no audit, `last_block_reasons`
            # empty. A silent, permanent halt of all real-money entries.
            #
            # A hung thread cannot be safely cancelled (that is the whole
            # A2 argument — killing a submit mid-flight orphans a real
            # broker order), so this does not try. It bounds the WAIT
            # instead: subsequent submits now fail FAST, LOUDLY and
            # fail-safe (entries refused, never counted-but-unrecorded).
            try:
                await asyncio.wait_for(
                    self._live_counters_lock.acquire(),
                    timeout=self._live_counters_lock_timeout_s(),
                )
            except (TimeoutError, asyncio.TimeoutError):
                self.last_block_reasons = ["live_counter_lock_timeout"]
                log.error(
                    "paper.live_counter_lock_timeout",
                    symbol=plan.symbol,
                    waited_s=self._live_counters_lock_timeout_s(),
                )
                await self._audit_live_lock_timeout(plan)
                return None
            _held.append(True)
            blocked = await self._live_ceilings_block(
                plan, intraday=not _crosses_close, levels=levels
            )
            if blocked:
                self.last_block_reasons = [f"live_ceiling:{b}" for b in blocked]
                log.error(
                    "paper.live_pre_flight_blocked",
                    symbol=plan.symbol,
                    qty=plan.qty,
                    failed=blocked,
                )
                return None

        # P.90 A3 — PAPER position ceilings (own-book scoped). PAPER had NO
        # notional caps before this: a single AAPL position reached $93k on
        # a $90k account. DEMO stays uncapped (virtual visual book).
        if self.mode == "PAPER":
            blocked = await self._paper_ceilings_block(plan)
            if blocked:
                self.last_block_reasons = [f"paper_ceiling:{b}" for b in blocked]
                log.warning(
                    "paper.paper_ceilings_blocked",
                    symbol=plan.symbol,
                    qty=plan.qty,
                    failed=blocked,
                )
                return None

        # P.101 review 8 — placed after the ceilings, so a ceiling refusal
        # (the LIVE daily counters' among them) is still what an unreadable
        # store reports first. Nothing has been sent yet. LIVE holds the
        # counter lock here, and submit()'s finally releases it.
        if self.mode in ("LIVE", "PAPER"):
            _guard_block = await self._entry_guards_block(plan)
            if _guard_block is not None:
                self.last_block_reasons = [f"entry_guard:{_guard_block}"]
                return None

        # P.90 (P.89 gap) — stamp the instance-attributed client_order_id
        # HERE: this call site always passed an explicit `bot-…` id, so
        # alpaca_client's `req.client_order_id or "tra-…"` fallback never
        # fired on the production submit path and every order stayed
        # "unlabeled" in the per-system attribution (and invisible to the
        # kill switch's own-order prefix matching).
        try:
            from app.modules.market_data.alpaca_client import _instance_tag

            coid = f"tra-{_instance_tag()}-{uuid.uuid4().hex[:12]}"
        except Exception:
            coid = f"bot-{uuid.uuid4().hex[:16]}"
        # P.58 — guarantee the protective legs sit on the valid side of
        # entry with broker-valid precision BEFORE the order reaches
        # Alpaca. This is the single fix for the ~50 rejects/day
        # (error 42210000) — wrong-side stops on ≥$1 names + 2-dp rounding
        # crossing the $0.01 margin on sub-$1 names. A repair is logged so
        # the upstream strategy bug stays visible.
        # P.70.B — spread-aware entry order type (PAPER/LIVE marketable-limit;
        # DEMO unchanged). A blown-out live spread skips the entry; the strategy
        # re-proposes next tick if the setup persists.
        entry_type, entry_limit, skip_reason, entry_fallback = (
            await self._entry_order_decision(plan, levels)
        )
        if skip_reason is not None:
            log.warning(
                "paper.entry_skipped_wide_spread",
                symbol=plan.symbol,
                side=plan.side,
                reason=skip_reason,
                tags=list(signal_tags),
            )
            # P.98 A4 — record WHY so the orchestrator audits
            # `executor_blocked:wide_spread:<bps>` instead of the bare
            # `executor_returned_none` (the largest skip bucket every window).
            self.last_block_reasons = [str(skip_reason)]
            return None
        # P.100 review C23 — in LIVE the order must be priced inside the
        # slippage the risk gate and the daily counter assumed. The gate
        # prices the plan entry, the counter books `worst_case_entry`, and
        # both were blind to what `_entry_order_type` actually sends: a
        # marketable limit off the LIVE quote (unbounded against the plan —
        # a stock that ran from 100 to 104 since the signal ships a 104.05
        # limit carrying 3x the planned risk) or, with no fresh quote, a
        # market order with no price bound at all. Refusing both costs a
        # trade the setup no longer justifies; PAPER keeps the fallback.
        if self.mode == "LIVE":
            _plan_entry = float(getattr(plan, "entry_price", 0.0) or 0.0)
            if entry_type != "limit" or not entry_limit:
                # P.100 verification V07 — name the real cause. A marketable
                # limit that would sit on or past the order's own target (a
                # tight target inside the 2-cent / 15 bps offset) is a
                # bracket problem, not a quote problem.
                _cause = entry_fallback or "no_quote"
                if _cause == "bracket_crossed":
                    log.warning(
                        "paper.live_entry_bracket_crossed",
                        symbol=plan.symbol,
                        side=plan.side,
                        stop=levels.stop,
                        target=levels.target,
                        note=(
                            "the marketable limit would cross this order's own "
                            "bracket - LIVE entry refused"
                        ),
                    )
                    self.last_block_reasons = ["live_entry_bracket_crossed"]
                else:
                    log.warning(
                        "paper.live_entry_unpriced",
                        symbol=plan.symbol,
                        side=plan.side,
                        cause=_cause,
                        note="no usable quote to bound the price - LIVE entry refused",
                    )
                    self.last_block_reasons = [f"live_entry_unpriced:{_cause}"]
                return None
            _wc = self.worst_case_entry(plan.side, _plan_entry)
            _side = str(plan.side or "").upper()
            if (_side == "BUY" and float(entry_limit) > _wc) or (
                _side == "SELL" and float(entry_limit) < _wc
            ):
                _drift = (
                    abs(float(entry_limit) - _plan_entry) / _plan_entry * 10_000.0
                    if _plan_entry > 0
                    else 0.0
                )
                log.warning(
                    "paper.live_entry_price_drift",
                    symbol=plan.symbol,
                    side=plan.side,
                    plan_entry=_plan_entry,
                    limit=entry_limit,
                    worst_case=round(_wc, 4),
                )
                self.last_block_reasons = [f"live_entry_price_drift:{_drift:.0f}bps"]
                return None
        # P.90 A1 — the LUNR mechanism fix. day-TIF child legs are canceled
        # by Alpaca at the close, so a multi-day position used to lose its
        # stop AND target at 16:00 on entry day and ride naked for the rest
        # of its life (LUNR sat 9 days unprotected and ate a −13.9% gap).
        # A plan whose horizon crosses today's close now gets GTC legs that
        # survive nights/weekends; intraday plans keep day-TIF. The EOD
        # flatten pass (orchestrator) cancels any GTC ENTRY that never
        # filled, so a stale marketable-limit can't fill days later.
        tif: str = "gtc" if _crosses_close else "day"
        req = BracketRequest(
            symbol=plan.symbol,
            side=plan.side,
            qty=plan.qty,
            entry_type=entry_type,
            limit_price=entry_limit,
            take_profit_price=levels.target,
            stop_price=levels.stop,
            stop_limit_price=levels.stop_limit,
            tif=tif,  # type: ignore[arg-type]
            client_order_id=coid,
        )

        try:
            order = await self.alpaca.submit_bracket(req)
        except BrokerSubmitAmbiguous as e:
            return await self._handle_ambiguous_submit(plan, levels, coid, e)
        except Exception as e:
            log.error(
                "paper.submit_failed",
                symbol=plan.symbol,
                qty=plan.qty,
                err=str(e),
            )
            # P.98 A4 — surface the failure class (never the message: broker
            # errors can echo request details) as the executor's block reason.
            self.last_block_reasons = [
                f"broker_submit_failed:{type(e).__name__}"
            ]
            return None

        # P.60.F — count this filled LIVE order toward today's aggregates so
        # the next submit's daily ceilings see the running total. Increment
        # AFTER a successful broker submit; the gate above read the pre-submit
        # totals (i.e. "would this order push me over").
        # P.62.E2 — same-tick NOTIONAL for the LIVE margin check, whose base
        # is the broker's fills-only position list (a just-submitted order is
        # genuinely missing from it). The own-book COUNT is NOT bumped here
        # any more (review C1): the OPEN row persisted below is what the
        # concurrent/exposure caps read; only a persist FAILURE (further
        # down) leaves an untracked broker order worth counting.
        _this_notional = abs(
            int(getattr(plan, "qty", 0) or 0)
            * float(getattr(plan, "entry_price", 0.0) or 0.0)
        )
        if self.mode in ("LIVE", "PAPER"):
            self._live_pending_value += _this_notional
        if self.mode == "LIVE":
            # P.95 A1 — still inside submit()'s held lock (released only in
            # its `finally`). This survived only because the gate's hydrate
            # had already set _live_counters_loaded; relying on that
            # ordering is the fragility that produced the deadlock.
            await self._ensure_live_day_locked()
            self._live_trades_today += 1
            # P.95 A4 — the REPAIRED stop, matching what the gate priced
            # and what the broker holds. On the raw stop this counter
            # under-recorded by up to 25x and compounded all session.
            # P.100 C7 — count the same WORST-CASE entry the gate priced,
            # so the running total can never under-record what the order
            # could cost. `_true_up_live_risk` corrects it to the actual
            # fill once the broker reports one.
            _qty = int(getattr(plan, "qty", 0) or 0)
            _booked = abs(
                _qty
                * (
                    self.worst_case_entry(
                        plan.side, float(getattr(plan, "entry_price", 0.0) or 0.0)
                    )
                    - float(levels.stop)
                )
            )
            self._live_risk_today += _booked
            _oid = str(getattr(order, "id", "") or "")
            if _oid:
                # P.100 review C24 — stamped with its ET day: a fill that
                # lands after the counter rolled must not subtract yesterday's
                # booking from today's total.
                self._live_risk_booked[_oid] = (
                    _booked, _qty, float(levels.stop), self._live_day
                )
                # Bounded: a day's LIVE orders are ~10, but never unbounded.
                while len(self._live_risk_booked) > 500:
                    self._live_risk_booked.pop(
                        next(iter(self._live_risk_booked)), None
                    )
            # Persist immediately: the whole point is that a crash between
            # this order and the next boot must not hand back a fresh cap.
            await self._persist_live_counters()

        # Persist trade as OPEN.
        now = datetime.now(UTC).replace(tzinfo=None)
        payload: dict[str, Any] = {
            "symbol": plan.symbol,
            "side": plan.side,
            "entry_time": now,
            "entry_price": plan.entry_price,
            "qty": plan.qty,
            "signal_score": signal_score,
            "signal_tags": list(signal_tags),
            "regime": regime,
            "price_tier": plan.price_tier,
            "atr_stop_mult": plan.atr_stop_mult,
            "atr_target_mult": plan.atr_target_mult,
            "max_hold_seconds": plan.max_hold_seconds,
            # P.95 N1 — the REPAIRED bracket. These columns used to carry
            # `plan.*` while the broker got `levels.*`, so `stop_price`
            # named a stop that did not exist at Alpaca (~50 repairs/day
            # historically) and every realized-R attribution built on it
            # inherited the fiction.
            "stop_price": levels.stop,
            "target_price": levels.target,
            # P.26 shadow-DEMO — tag DEMO trades distinctly so the P.25
            # attribution panel + later PAPER/LIVE filtering can tell
            # them apart from real broker fills.
            # P.57 — PAPER trades were mis-tagged "LIVE" (the old else
            # branch). Tag each mode honestly: DEMO / PAPER / LIVE. No
            # behaviour gates on `source` (every "LIVE" check in the tree
            # is `mode ==`, not `source ==`), so this is a display/
            # attribution correctness fix — the trade log + CSV export +
            # /api/trades now show PAPER fills as PAPER.
            "source": (
                "DEMO" if self.mode == "DEMO"
                else "PAPER" if self.mode == "PAPER"
                else "LIVE"
            ),
            "status": "OPEN",
            "alpaca_order_id": order.id,
            "idempotency_key": coid,
            "sm_state": "PENDING_FILL",
        }
        try:
            trade_id = await self.trades.insert(payload)
        except Exception as e:
            log.error(
                "paper.persist_failed",
                symbol=plan.symbol,
                err=str(e),
                # Don't try to cancel — reconciler will catch it.
            )
            # P.98 A4 — the broker HAS the order; the book does not. Say so
            # in the audit (`executor_blocked:persist_failed:<ExcType>`).
            self.last_block_reasons = [f"persist_failed:{type(e).__name__}"]
            # Review C1 — the broker HAS this order but the own book does
            # not: count it as an untracked pending open/notional for the
            # rest of this tick so the concurrent/exposure/PDT gates still
            # see it (the reconciler adopts it within ~30 s).
            if self.mode in ("LIVE", "PAPER"):
                # P.91 Batch 5 — durable, not per-tick (see
                # `_untracked_orders`): the position is real at the broker
                # until the reconciler adopts it.
                self._note_untracked_order(
                    str(getattr(order, "id", "")), plan.symbol, _this_notional
                )
            return None

        self._order_index[order.id] = trade_id
        # P.57 — register the bracket's child legs so their async
        # stop/target fills resolve to THIS trade in handle_fill and close
        # it immediately (instead of waiting for the Reconciler). `order`
        # is the mapped OrderRef; _map_order already recursed `legs` into
        # child OrderRefs that each carry their own `.id`. DEMO brackets
        # return no legs (synthetic), so this is a no-op there — the
        # DemoBroker re-uses the parent id for its exit fills.
        owned_ids: set[str] = {str(order.id)}
        for leg in (getattr(order, "legs", None) or []):
            lid = getattr(leg, "id", None)
            if lid:
                self._order_index[str(lid)] = trade_id
                owned_ids.add(str(lid))
                self._leg_ids.add(str(lid))
        self._trade_order_ids[trade_id] = owned_ids
        # P.99 review — DemoBroker fills the entry INSIDE submit_bracket,
        # before this row existed, so handle_fill dropped that fill as an
        # unknown order and every DEMO row stayed PENDING_FILL for life. A
        # max-hold close then took the never-filled path and stamped filled
        # virtual trades CANCELED/NEVER_FILLED with no P&L. Book the fill the
        # broker reported, now that the row and its index exist.
        if (
            self.mode == "DEMO"
            and str(getattr(order, "status", "") or "").lower() == "filled"
        ):
            await self._book_reported_entry_fill(trade_id, order, plan, coid)
        if self.broadcaster is not None:
            self.broadcaster.publish(
                "TRADES",
                {
                    "id": trade_id,
                    "symbol": plan.symbol,
                    "side": plan.side,
                    "qty": plan.qty,
                    "entry_price": plan.entry_price,
                    # P.95 N1 — broker truth, matching the persisted row.
                    "stop_price": levels.stop,
                    "target_price": levels.target,
                    "status": "OPEN",
                    "signal_score": signal_score,
                    "signal_tags": list(signal_tags),
                    "regime": regime,
                },
            )
        log.info(
            "paper.submitted",
            trade_id=trade_id,
            symbol=plan.symbol,
            qty=plan.qty,
            order_id=order.id,
            score=signal_score,
        )
        return SubmitResult(
            trade_id=trade_id,
            alpaca_order_id=order.id,
            client_order_id=coid,
        )

    def _forget_trade(self, trade_id: int, *, also: str | None = None) -> None:
        """P.57 — drop every alpaca order id (parent + child legs) a closed
        trade owned from `_order_index`, so no stale child id lingers after
        the sibling bracket leg is cancelled. `also` purges a one-off id
        (e.g. a reconciled trade we never tracked)."""
        if self._drop_guard(trade_id):
            self._schedule_persist_guards()
        ids = self._trade_order_ids.pop(trade_id, None)
        if ids:
            for oid in ids:
                self._order_index.pop(oid, None)
                self._leg_ids.discard(oid)
        self._index_fetch_attempts.pop(trade_id, None)
        if also is not None:
            self._order_index.pop(also, None)
            self._leg_ids.discard(also)

    def _index_trade_orders(
        self, trade_id: int, parent_oid: str, order: Any | None
    ) -> set[str]:
        """Register a trade's entry order, plus any bracket legs ``order``
        carries, in the order→trade maps. Merges with ids already known."""
        owned: set[str] = set(self._trade_order_ids.get(trade_id, ()))
        owned.add(parent_oid)
        self._order_index[parent_oid] = trade_id
        for leg in (getattr(order, "legs", None) or []):
            lid = getattr(leg, "id", None)
            if lid:
                self._order_index[str(lid)] = trade_id
                owned.add(str(lid))
                self._leg_ids.add(str(lid))
        self._trade_order_ids[trade_id] = owned
        return owned

    async def _ensure_trade_indexed(self, trade: Any) -> None:
        """P.99 INC-3 — make sure close() knows every order a trade owns.

        A row the reconciler re-opened (Direction 3), or one whose legs the
        boot rehydrate could not read, is missing from `_trade_order_ids` or
        known by its entry id alone. close() then cancelled nothing, the
        bracket legs kept holding the shares, and every close_position was
        refused "insufficient qty available" (SPY 173 on 2026-09-10). Fetch
        the entry order with its legs, as the kill switch does — at most
        INDEX_FETCH_MAX_ATTEMPTS times per trade. Best-effort: a failed read
        still indexes the entry id."""
        try:
            tid = int(trade.id)
        except (AttributeError, TypeError, ValueError):
            return
        entry_oid = str(getattr(trade, "alpaca_order_id", "") or "")
        if not entry_oid:
            return
        known = self._trade_order_ids.get(tid)
        if known is not None and len(known) > 1:
            return
        order = None
        get_order = getattr(self.alpaca, "get_order", None)
        attempts = self._index_fetch_attempts.get(tid, 0)
        if get_order is not None and attempts < INDEX_FETCH_MAX_ATTEMPTS:
            self._index_fetch_attempts[tid] = attempts + 1
            try:
                try:
                    order = await get_order(entry_oid, nested=True)
                except TypeError:
                    order = await get_order(entry_oid)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — best-effort
                if isinstance(e, AlpacaCircuitOpen) or _is_transient_drop(e):
                    # P.99 review — the broker never answered (the breaker is
                    # open, or DNS / the connection dropped). Keep the
                    # per-trade budget for a read that can succeed; otherwise
                    # one bad half-minute leaves the trade unable to learn its
                    # legs until the next restart.
                    self._index_fetch_attempts[tid] = attempts
                log.info(
                    "paper.index_fetch_err",
                    trade_id=tid,
                    order_id=entry_oid,
                    err=str(e),
                )
                order = None
        owned = self._index_trade_orders(tid, entry_oid, order)
        if len(owned) > max(1, len(known or ())):
            log.info("paper.trade_orders_indexed", trade_id=tid, orders=len(owned))

    async def _await_legs_released(self, trade_id: int, trade: Any) -> None:
        """P.99 INC-1 — wait, bounded, for a trade's bracket legs to stop
        holding shares after close() cancelled them.

        Reads the entry order with its legs every LEG_RELEASE_POLL_S, at most
        LEG_RELEASE_POLL_ATTEMPTS times, and returns as soon as every leg
        reports a released status, the legs cannot be seen, or a read fails.
        Never raises (cancellation propagates)."""
        get_order = getattr(self.alpaca, "get_order", None)
        entry_oid = str(getattr(trade, "alpaca_order_id", "") or "")
        if get_order is None or not entry_oid:
            return
        for _ in range(max(1, int(LEG_RELEASE_POLL_ATTEMPTS))):
            await asyncio.sleep(LEG_RELEASE_POLL_S)
            try:
                try:
                    order = await get_order(entry_oid, nested=True)
                except TypeError:
                    return  # a broker that cannot show legs: nothing to wait on
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.info("paper.leg_release_read_err", trade_id=trade_id, err=str(e))
                return
            legs = list(getattr(order, "legs", None) or [])
            if not legs:
                return
            if all(
                str(getattr(leg, "status", "") or "").lower() in _LEG_RELEASED
                for leg in legs
            ):
                log.info("paper.legs_released", trade_id=trade_id)
                return
        log.info("paper.leg_release_wait_capped", trade_id=trade_id)

    async def settled_exit_legs(
        self, trade: Any, *, wait: bool = True, why: dict[str, Any] | None = None
    ) -> tuple[int, float | None] | None:
        """P.101 review 5 — how many of this trade's shares its bracket legs
        have already sold, once no leg can sell more.

        Returns (exited_qty, average exit price or None), or None when the
        legs cannot be read or are still working after the bounded wait
        (``wait``: up to LEG_RELEASE_POLL_ATTEMPTS more reads,
        LEG_RELEASE_POLL_S apart). A broker that cannot show legs, or a trade
        with no entry order id, returns (0, None).

        Nothing in the book shrinks a row's qty when a leg fills part of it
        (handle_fill leaves a partial exit for the reconciler), so a close of
        the row's full qty after a leg sold some sells shares the row no
        longer holds — on a shared account, or next to the operator's own
        shares, the broker accepts it.

        P.101 review 6 — ``why``, when given, is filled in on None:
        ``reason`` is "read_error" or "working", and for "working"
        ``working_ids`` lists the exit legs that could still fill."""
        get_order = getattr(self.alpaca, "get_order", None)
        entry_oid = str(getattr(trade, "alpaca_order_id", "") or "")
        if get_order is None or not entry_oid:
            return (0, None)
        working_ids: list[str] = []
        try:
            tid = int(getattr(trade, "id", 0) or 0)
        except (TypeError, ValueError):
            tid = 0
        side = str(getattr(trade, "side", "BUY") or "BUY").upper()
        exit_side = "SELL" if side == "BUY" else "BUY"
        polls = max(1, int(LEG_RELEASE_POLL_ATTEMPTS)) if wait else 0
        for attempt in range(1 + polls):
            if attempt:
                await asyncio.sleep(LEG_RELEASE_POLL_S)
            try:
                try:
                    order = await get_order(entry_oid, nested=True)
                except TypeError:
                    return (0, None)  # a broker that cannot show legs
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("paper.exit_legs_read_err", trade_id=tid, err=str(e))
                if why is not None:
                    why["reason"] = "read_error"
                return None
            legs = list(getattr(order, "legs", None) or [])
            if tid and legs:
                # A later close cancels legs it learns about here.
                with contextlib.suppress(Exception):
                    self._index_trade_orders(tid, entry_oid, order)
            exited = 0
            value = 0.0
            priced = 0
            released = True
            working_ids = []
            for leg in legs:
                leg_side = str(getattr(leg, "side", "") or "").upper()
                if leg_side and leg_side != exit_side:
                    continue
                status = str(getattr(leg, "status", "") or "").lower()
                if status not in _LEG_RELEASED:
                    released = False
                    if getattr(leg, "id", None):
                        working_ids.append(str(leg.id))
                try:
                    q = int(float(getattr(leg, "filled_qty", None)))
                except (TypeError, ValueError):
                    q = None
                if q is None:
                    try:
                        q = int(getattr(leg, "qty", 0) or 0) if status == "filled" else 0
                    except (TypeError, ValueError):
                        q = 0
                if q <= 0:
                    continue
                exited += q
                try:
                    px = float(getattr(leg, "filled_avg_price", None) or 0)
                except (TypeError, ValueError):
                    px = 0.0
                if math.isfinite(px) and px > 0:
                    value += q * px
                    priced += q
            if released:
                avg = (value / priced) if exited and priced == exited else None
                return (exited, avg)
        log.warning("paper.exit_legs_still_working", trade_id=tid)
        if why is not None:
            why["reason"] = "working"
            why["working_ids"] = list(working_ids)
        return None

    async def _finish_from_leg_fills(
        self, trade: Any, exited: int, price: float | None
    ) -> bool:
        """P.101 review 5 — the bracket legs sold the whole row: close the
        row from their fills, as handle_fill would have, instead of sending a
        close for shares that are already gone."""
        tid = int(getattr(trade, "id", 0) or 0)
        qty = int(getattr(trade, "qty", 0) or 0)
        if price is None or qty <= 0 or exited != qty:
            log.warning(
                "paper.close_legs_filled_unpriced",
                trade_id=tid, exited=exited, qty=qty,
                note="the legs sold this row but their price is unknown - left for the reconciler",
            )
            return False
        entry_px = float(getattr(trade, "entry_price", 0.0) or 0.0)
        side = str(getattr(trade, "side", "BUY") or "BUY").upper()
        sign = 1.0 if side == "BUY" else -1.0
        pnl = (price - entry_px) * qty * sign
        denom = entry_px * qty
        reason = self._infer_exit_reason(trade, price)
        exit_slip_bps = self._adverse_bps(
            "SELL" if sign > 0 else "BUY",
            self._bracket_exit_reference(trade, reason),
            price,
        )
        try:
            closed_now = await close_trade_if_open(
                self.trades,
                tid,
                exit_time=datetime.now(UTC).replace(tzinfo=None),
                exit_price=price,
                pnl=round(pnl, 2),
                pnl_pct=(pnl / denom) if denom else 0.0,
                reason=reason,
                status="CLOSED",
                sm_state="CLOSED",
                exit_slippage_bps=exit_slip_bps,
                realized_slippage_bps_round_trip=self._round_trip_bps(
                    getattr(trade, "slippage_bps", None), exit_slip_bps
                ),
            )
        except Exception as e:  # noqa: BLE001
            log.warning("paper.close_persist_err", trade_id=tid, err=str(e))
            return False
        self._forget_trade(tid)
        if not closed_now:
            return True
        log.warning(
            "paper.close_found_legs_already_sold",
            trade_id=tid, symbol=getattr(trade, "symbol", None),
            exit_price=price, reason=reason,
        )
        if self.broadcaster is not None:
            with contextlib.suppress(Exception):
                self.broadcaster.publish(
                    "TRADES",
                    {
                        "id": tid,
                        "symbol": getattr(trade, "symbol", None),
                        "exit_price": price,
                        "pnl": round(pnl, 2),
                        "reason": reason,
                        "status": "CLOSED",
                        "event": "CLOSE",
                    },
                )
        await self._notify_close(tid)
        return True

    async def _book_reported_entry_fill(
        self, trade_id: int, order: Any, plan: Any, coid: str
    ) -> None:
        """P.99 review — record the entry fill a broker reported in its submit
        response (DemoBroker). Best-effort: a failure leaves the row as it was."""
        try:
            price = float(getattr(order, "filled_avg_price", 0) or 0)
        except (TypeError, ValueError):
            price = 0.0
        if price <= 0:
            return
        try:
            await self.handle_fill(
                Fill(
                    order_id=str(order.id),
                    client_order_id=str(
                        getattr(order, "client_order_id", "") or coid or ""
                    ),
                    symbol=plan.symbol,
                    side=plan.side,
                    qty=int(plan.qty),
                    price=price,
                    ts=datetime.now(UTC),
                    leg="entry",
                ),
                signal_price=plan.entry_price,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("paper.reported_entry_fill_err", trade_id=trade_id, err=str(e))

    async def _finish_lost_demo_position(self, trade_id: int) -> bool:
        """P.99 review — DemoBroker keeps its virtual positions in memory, so a
        restart loses them. With DEMO rows now ENTERED, closing such a row
        finds nothing to sell and would be refused on every sweep until the
        boot cleanup an hour later. Finish it the way that cleanup does."""
        try:
            cur = await self.trades.get(trade_id)
        except Exception:  # noqa: BLE001
            cur = None
        if cur is None or cur.status != "OPEN":
            return False  # the virtual exit fill closed it meanwhile
        try:
            await self.trades.update_fields(
                trade_id,
                status="CANCELED",
                reason="ORPHANED_AT_RESTART_DEMO",
                exit_time=datetime.now(UTC).replace(tzinfo=None),
                sm_state="CANCELED",
            )
        except Exception as e:  # noqa: BLE001
            log.warning("paper.lost_demo_position_err", trade_id=trade_id, err=str(e))
            return False
        log.warning("paper.demo_position_lost_at_restart", trade_id=trade_id)
        self._forget_trade(trade_id)
        return True

    def _is_foreign_demo_row(self, trade: Any) -> bool:
        """P.99 review — a DEMO row (its entry id is "demo-…") seen by a PAPER
        or LIVE executor, which happens when a row is left OPEN across a mode
        switch (the database is one file for every mode)."""
        return self.mode in ("PAPER", "LIVE") and str(
            getattr(trade, "alpaca_order_id", "") or ""
        ).startswith("demo-")

    async def _finish_foreign_demo_row(self, trade_id: int, trade: Any) -> bool:
        """P.99 review — the virtual broker that held this row is gone, so
        nothing can be read, cancelled or sold for it here. Each read used to
        strike the shared circuit breaker, and a close_position would have
        sold real shares of the same symbol on this account. Finish the row
        on that fact, with a reason that says so."""
        try:
            await self.trades.update_fields(
                trade_id,
                status="CANCELED",
                reason="ORDER_NOT_AT_BROKER",
                exit_time=datetime.now(UTC).replace(tzinfo=None),
                sm_state="CANCELED",
            )
        except Exception as e:  # noqa: BLE001
            log.warning("paper.foreign_demo_row_err", trade_id=trade_id, err=str(e))
            return False
        log.warning(
            "paper.demo_row_finished_outside_demo",
            trade_id=trade_id,
            symbol=getattr(trade, "symbol", None),
            order=str(getattr(trade, "alpaca_order_id", "") or ""),
            mode=self.mode,
        )
        self._forget_trade(trade_id)
        return True

    @staticmethod
    def _order_has_fill(order: Any) -> bool:
        """True when a broker order reports ANY fill activity."""

        def _num(v: Any) -> float:
            try:
                return float(v or 0)
            except (TypeError, ValueError):
                return 0.0

        status = str(getattr(order, "status", "") or "").lower()
        return (
            _num(getattr(order, "filled_qty", 0)) > 0
            or _num(getattr(order, "filled_avg_price", None)) > 0
            or status in ("filled", "partially_filled")
        )

    async def _cancel_pending_entry(self, trade_id: int, trade: Any) -> bool:
        """P.99 INC-2 — finish a PENDING_FILL row on broker proof only.

        The old path cancelled every order the trade owned and stamped
        CANCELED/NEVER_FILLED unless a re-read showed a fill — and stamped
        anyway when the re-read failed. On 2026-09-10 the dead trade stream
        had missed SPY's entry fill: the row went CANCELED with 173 live
        shares behind it, and the reconciler had to re-adopt the position.

          1. Read the entry order. A failed read or any fill → return False
             and leave the row alone (the reconciler books a fill in ~30 s).
          2. Unless it is already terminal, cancel the ENTRY only (Alpaca
             cancels a bracket's legs with their parent). A refusal that is
             not about the order's own state → return False.
          3. Read again. Only a terminal status with no fill stamps the row;
             the legs are then cancelled best-effort.

        Returns True only when the row was stamped CANCELED."""
        cancel = self.alpaca.cancel_order
        get_order = self.alpaca.get_order
        entry_oid = str(getattr(trade, "alpaca_order_id", "") or "")
        symbol = getattr(trade, "symbol", None)
        try:
            order = await get_order(entry_oid)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning(
                "paper.pending_entry_read_err",
                trade_id=trade_id, order=entry_oid, err=str(e),
            )
            return False
        status = str(getattr(order, "status", "") or "").lower()
        if self._order_has_fill(order):
            if status not in ("filled", "closed") and status not in TERMINAL_NO_FILL:
                # P.99 review — a PARTIAL fill still working for the rest.
                # Stop the rest, which could otherwise fill days later on a
                # dead signal, so the order ends and the reconciler books the
                # filled shares as the position. The row stays PENDING_FILL
                # until it does; the next close then sells what filled.
                try:
                    await cancel(entry_oid)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    if not _is_order_state_reject(e):
                        log.warning(
                            "paper.partial_entry_cancel_err",
                            trade_id=trade_id, order=entry_oid, err=str(e),
                        )
                log.warning(
                    "paper.pending_entry_partially_filled",
                    trade_id=trade_id, symbol=symbol, order=entry_oid,
                    filled_qty=getattr(order, "filled_qty", None),
                )
                return False
            log.warning(
                "paper.pending_entry_already_filled",
                trade_id=trade_id, symbol=symbol, order=entry_oid,
            )
            return False
        if status not in TERMINAL_NO_FILL:
            try:
                await cancel(entry_oid)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                if not _is_order_state_reject(e):
                    log.warning(
                        "paper.pending_entry_cancel_err",
                        trade_id=trade_id, order=entry_oid, err=str(e),
                    )
                    return False
            try:
                order = await get_order(entry_oid)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning(
                    "paper.pending_entry_reread_err",
                    trade_id=trade_id, order=entry_oid, err=str(e),
                )
                return False
            if self._order_has_fill(order):
                log.warning(
                    "paper.cancel_lost_race_to_fill",
                    trade_id=trade_id, symbol=symbol, order=entry_oid,
                )
                return False
            status = str(getattr(order, "status", "") or "").lower()
            if status not in TERMINAL_NO_FILL:
                log.info(
                    "paper.pending_entry_cancel_unconfirmed",
                    trade_id=trade_id, order=entry_oid, status=status,
                )
                return False
        try:
            await self.trades.update_fields(
                trade_id,
                status="CANCELED",
                reason="NEVER_FILLED",
                exit_time=datetime.now(UTC).replace(tzinfo=None),
                sm_state="CANCELED",
            )
        except Exception as e:
            log.warning("paper.close_never_filled_err", trade_id=trade_id, err=str(e))
            return False
        legs = [
            oid for oid in self._trade_order_ids.get(trade_id, ()) if oid != entry_oid
        ]
        self._forget_trade(trade_id)
        for lid in legs:
            try:
                await cancel(str(lid))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — legs die with their parent anyway
                pass
        return True

    async def rehydrate_order_index(self) -> int:
        """P.90 B3 — rebuild the in-memory order→trade map after a restart.

        `_order_index`/`_trade_order_ids`/`_leg_ids` die with the process,
        so a stop/target fill arriving after a restart hit the
        unknown-order path and the exit fell to the reconciler's
        estimated-price fallback (~30-60s late, quote-mid mark). Rebuild
        from the book: every OPEN row's own `alpaca_order_id` plus its
        bracket child-leg ids from ONE nested list_orders call.
        Best-effort — a failed broker read still indexes the parent ids.
        Returns the number of trades re-indexed.
        """
        await self.hydrate_guards()
        try:
            rows = list(await self.trades.list_open())
        except Exception as e:
            log.warning("paper.rehydrate_book_read_err", err=str(e))
            return 0
        if not rows:
            return 0
        orders_by_id: dict[str, Any] = {}
        try:
            orders = await self.alpaca.list_orders(status="all", limit=500)
            for o in orders or []:
                orders_by_id[str(getattr(o, "id", ""))] = o
        except Exception as e:
            log.warning("paper.rehydrate_orders_read_err", err=str(e))
        # P.98 (review) — a MULTI_DAY hold can now run 35 days; on a busy
        # shared account its parent is easily past the newest-500 page, and
        # its stop/target leg ids would never be re-indexed. Fetch any
        # missing parent individually (nested, so its legs come back too).
        get_order = getattr(self.alpaca, "get_order", None)
        if get_order is not None and orders_by_id is not None:
            _budget = 20
            for t in rows:
                oid = str(getattr(t, "alpaca_order_id", "") or "")
                if not oid or oid in orders_by_id or _budget <= 0:
                    continue
                _budget -= 1
                try:
                    try:
                        ref = await get_order(oid, nested=True)
                    except TypeError:
                        ref = await get_order(oid)
                except Exception as e:
                    log.warning(
                        "paper.rehydrate_order_fetch_err", order_id=oid, err=str(e)
                    )
                    break
                if ref is not None:
                    orders_by_id[oid] = ref
        n = 0
        for t in rows:
            oid = str(getattr(t, "alpaca_order_id", "") or "")
            if not oid:
                continue
            self._index_trade_orders(int(t.id), oid, orders_by_id.get(oid))
            n += 1
        if n:
            log.info("paper.order_index_rehydrated", trades=n)
        return n

    @staticmethod
    def _infer_exit_reason(trade: Any, exit_price: float) -> str:
        """P.57 — real-Alpaca stop/target fills arrive with `leg=None` on a
        child order id, so the leg tag can't name the reason. Classify by
        which bracket level the fill landed closest to (the trade row stores
        `target_price` + `stop_price` from submit). pnl is computed from the
        fill price regardless — this only sets the human-readable reason."""
        try:
            px = float(exit_price)
        except (TypeError, ValueError):
            return "CLOSE"
        cands: list[tuple[str, float]] = []
        tp = getattr(trade, "target_price", None)
        sl = getattr(trade, "stop_price", None)
        if tp is not None:
            cands.append(("TARGET", abs(px - float(tp))))
        if sl is not None:
            cands.append(("STOP", abs(px - float(sl))))
        if not cands:
            return "CLOSE"
        return min(cands, key=lambda c: c[1])[0]

    # ───────────── P.98 B2 — measured slippage on the trade row ─────────────
    #
    # `trades.slippage_bps` was NULL on every real row: its writer below
    # needed a `signal_price` that every fanout passes as None, so the only
    # realized-slippage evidence lived in slippage_log (reconciler-recovered
    # entries, P.82). Both legs are now measured against an HONEST reference
    # and persisted on the row (P.82 sign convention, adverse-positive):
    #   entry — the row's own INTENDED entry_price (set at submit, still
    #           intact while sm_state is PENDING_FILL), the same reference
    #           the reconciler's recovery path uses;
    #   exit  — a bracket child leg vs the row's stop_price / target_price;
    #           executor.close() vs a breaker-NEUTRAL peek quote mid captured
    #           BEFORE the close (else the last ring close). P.98 review2
    #           [C3]: never a `get_quote` read, which shares the REST breaker
    #           the close itself needs.
    # No reference → NULL. Only the close order's OWN broker fill is ever
    # measured (P.98 review2 [C5]): a quote-mid MARK used as the exit price —
    # close()'s own fallback, or a reconciler RECONCILED_EXTERNAL close that
    # landed inside the close window — would read ~0 by construction.

    @staticmethod
    def _adverse_bps(side: Any, reference: Any, fill_px: Any) -> float | None:
        """Signed adverse-positive bps of ONE fill vs its reference (None
        when either price is unusable). One definition project-wide — it
        lives beside its P.82 origin in the reconciler."""
        from app.modules.executor.reconciler import adverse_slippage_bps

        return adverse_slippage_bps(side, reference, fill_px)

    @staticmethod
    def _round_trip_bps(entry_bps: Any, exit_bps: Any) -> float | None:
        from app.modules.executor.reconciler import round_trip_slippage_bps

        return round_trip_slippage_bps(entry_bps, exit_bps)

    @staticmethod
    def _bracket_exit_reference(trade: Any, reason: str) -> float | None:
        """The row's own bracket level for a STOP / TARGET exit; None for a
        CLOSE (max-hold / manual / close-all — no bracket reference)."""
        if reason == "STOP":
            return getattr(trade, "stop_price", None)
        if reason == "TARGET":
            return getattr(trade, "target_price", None)
        return None

    def _last_ring_close(self, symbol: str) -> float | None:
        """Last 5-min ring close for `symbol` from an OPTIONALLY attached
        market-data aggregator (`self.market_data`, duck-typed
        `last_bar(symbol)`); None when nothing is attached or the ring is
        empty. Never raises."""
        md = getattr(self, "market_data", None)
        if md is None:
            return None
        try:
            bar = md.last_bar(symbol)
            close = getattr(bar, "close", None)
            if close is None or float(close) <= 0:
                return None
            # P.98 (review) — a stale bar is not a reference for a close
            # sent NOW. Beyond RING_CLOSE_MAX_AGE_S the measurement stays
            # NULL rather than scoring the fill against an old price.
            ts = getattr(bar, "ts", None)
            if ts is not None:
                _ts = ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
                if (datetime.now(UTC) - _ts).total_seconds() > RING_CLOSE_MAX_AGE_S:
                    return None
            return float(close)
        except Exception:
            return None

    async def _close_reference(self, symbol: str) -> tuple[float | None, Any]:
        """The exit reference for executor.close(), captured BEFORE the close
        order so it is the market the close was sent into: `(reference,
        quote)`.

        P.98 review2 [C3] — reads ONLY a broker-offered, breaker-NEUTRAL
        `peek_quote`, bounded by CLOSE_REFERENCE_TIMEOUT_S. The old
        `get_quote` read fed the broker's shared REST circuit breaker: with a
        failing data feed a reference read could open the breaker and the
        cancels + close_position that follow were refused — the exit, which
        matters, blocked by a measurement, which does not.

        A fresh two-sided quote gives `(mid, quote)`; otherwise the last ring
        close with no quote; with neither, `(None, None)` and the exit
        slippage stays NULL. Never raises (cancellation propagates).
        """
        peek = getattr(self.alpaca, "peek_quote", None)
        if peek is not None:
            try:
                q = await asyncio.wait_for(peek(symbol), CLOSE_REFERENCE_TIMEOUT_S)
                if q is not None and q.two_sided and q.is_fresh():
                    return float(q.mid), q
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — a measurement never blocks the exit
                pass
        return self._last_ring_close(symbol), None

    async def _await_close_fill(
        self, close_order: Any, trade: Any, want_qty: int | None = None
    ) -> float | None:
        """P.98 review 3 — the close order's REAL fill price, read back from
        the broker for a short bounded window, or None.

        Only for a real Alpaca venue ("paper" / "live"): a DEMO broker's close
        order already carries its fill. A full fill of this trade's qty is
        required; a partial, cancelled, rejected or unreadable order returns
        None and close() keeps its quote mark (with a NULL measurement), as
        before. Never raises (cancellation propagates) — the close itself was
        already accepted, and a measurement must not change that outcome."""
        try:
            if str(getattr(self, "mode", "") or "").upper() not in ("PAPER", "LIVE"):
                return None
            venue = getattr(self.alpaca, "venue", None)
            if not isinstance(venue, str) or venue not in ("paper", "live"):
                return None
            get_order = getattr(self.alpaca, "get_order", None)
            oid = getattr(close_order, "id", None)
            if get_order is None or not isinstance(oid, (str, int)) or not str(oid):
                return None
            if want_qty is None:
                want_qty = int(getattr(trade, "qty", 0) or 0)
        except Exception:  # noqa: BLE001
            return None
        for attempt in range(max(1, int(CLOSE_FILL_POLL_ATTEMPTS))):
            if attempt:
                await asyncio.sleep(CLOSE_FILL_POLL_DELAY_S)
            try:
                res = get_order(str(oid))
                if not inspect.isawaitable(res):
                    return None
                ref = await res
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — a measurement never blocks
                log.info("paper.close_fill_read_err", order_id=str(oid), err=str(e))
                return None
            status = getattr(ref, "status", None)
            if not isinstance(status, str):
                return None
            status = status.lower()
            if status in ("canceled", "cancelled", "expired", "rejected"):
                return None
            if status != "filled":
                continue
            fap = getattr(ref, "filled_avg_price", None)
            if isinstance(fap, bool) or not isinstance(fap, (int, float)):
                return None
            px = float(fap)
            if not math.isfinite(px) or px <= 0:
                return None
            filled_qty = getattr(ref, "filled_qty", None)
            if (
                isinstance(filled_qty, int)
                and not isinstance(filled_qty, bool)
                and want_qty
                and filled_qty < want_qty
            ):
                return None
            return px
        return None

    async def _persist_close_slippage(
        self, row: Any, *, reference: float | None, fill_px: Any
    ) -> None:
        """Best-effort: write exit + round-trip bps onto an already-CLOSED
        row (the row closed while close() was in flight) when the row has no
        exit measurement yet and a reference exists.

        P.98 review2 [C5] — `fill_px` must be the CLOSE ORDER's own broker
        fill as close() holds it; None means there is nothing to measure. The
        row's `exit_price` is never used: whoever closed the row inside the
        close window may have written a quote-mid MARK (a reconciler
        RECONCILED_EXTERNAL close), and a mid measured against a mid reads ~0
        by construction. Never raises."""
        try:
            if row is None or reference is None or fill_px is None:
                return
            if getattr(row, "exit_slippage_bps", None) is not None:
                return
            exit_side = "SELL" if str(getattr(row, "side", "")).upper() == "BUY" else "BUY"
            exit_slip = self._adverse_bps(exit_side, reference, fill_px)
            if exit_slip is None:
                return
            await self.trades.update_fields(
                int(row.id),
                exit_slippage_bps=exit_slip,
                realized_slippage_bps_round_trip=self._round_trip_bps(
                    getattr(row, "slippage_bps", None), exit_slip
                ),
            )
        except Exception as e:
            log.warning(
                "paper.close_slippage_persist_err",
                trade_id=getattr(row, "id", None),
                err=str(e),
            )

    async def handle_fill(self, fill: Fill, *, signal_price: float | None) -> None:
        """Update DB on entry/exit fills + record slippage.

        `signal_price` is the executor's expected entry price (plan.entry_price)
        when this fill is the entry leg, else None for child legs.
        """
        trade_id = self._order_index.get(fill.order_id)
        if trade_id is None:
            # Could be the take-profit or stop-loss leg of an existing bracket.
            # Reconciler will reconcile asynchronously; we don't block here.
            # P.90 B3 — WARN, not debug: on the shared account an unknown
            # fill is either another install's activity (benign) or OUR
            # order after a restart wiped the index (a missed close). The
            # rehydration pass makes the latter rare; when it still
            # happens it must be visible.
            log.warning("paper.fill_unknown_order", order_id=fill.order_id)
            return

        # P.50.E1 — EXIT-leg handling. DemoBroker bracket exits (stop /
        # target / max-hold / close-all) re-emit the SAME order_id with
        # the OPPOSITE side (+ a `leg` tag on bracket legs). Before this
        # fix every fill fell through to the entry branch below: the exit
        # fill OVERWROTE entry_price with the exit price and the row
        # stayed OPEN forever (the P.46.D stuck-demo-trades incident) —
        # so `pnl` was never written, `realized_pnl_today()` summed an
        # empty set, and the DailyLossBreaker stayed blind to realized
        # losses despite P.50.B1. Detect exits and close the row with
        # computed P&L instead.
        trade = None
        try:
            trade = await self.trades.get(trade_id)
        except Exception as e:
            log.warning("paper.fill_trade_load_err", trade_id=trade_id, err=str(e))
        if trade is None:
            # AUDIT FIX — the row failed to load (DB error) or vanished.
            # Do NOT fall through to the entry path below: an exit fill
            # would otherwise be mis-classified as an entry and OVERWRITE
            # entry_price, leaving the row OPEN with no pnl. Drop it; the
            # Reconciler closes the position on its next pass.
            log.warning(
                "paper.fill_trade_unresolved",
                trade_id=trade_id,
                order_id=fill.order_id,
            )
            return

        is_exit = fill.leg in ("stop_loss", "take_profit")
        if (
            not is_exit
            and trade is not None
            and getattr(trade, "side", None)
            and fill.side != trade.side
        ):
            # Max-hold / manual close-all exits carry leg=None but the
            # flipped side gives them away.
            is_exit = True

        if is_exit and trade is not None:
            if trade.status != "OPEN":
                # Already closed (e.g. close() raced us) — just drop the
                # index entries for this trade.
                self._forget_trade(trade_id, also=fill.order_id)
                return
            # P.57 — real Alpaca can PARTIALLY fill a stop/target child leg
            # across several executions (each trade-update event carries the
            # incremental qty). Closing on the first partial would book only
            # part of the exit and then _forget the order id, silently
            # dropping the remaining fills. Only finalize on a full-size
            # fill; leave a partial OPEN (id stays registered) so the
            # Reconciler closes it with the child order's BLENDED
            # filled_avg_price once the position is flat.
            trade_qty = int(trade.qty or 0)
            exit_qty = int(fill.qty or 0)
            if exit_qty <= 0:
                # AUDIT FIX — a 0-qty fill is malformed; never close a
                # position on it. Leave the row OPEN for the Reconciler
                # (which closes once the position is actually flat).
                log.warning(
                    "paper.zero_qty_exit_fill",
                    trade_id=trade_id,
                    symbol=fill.symbol,
                )
                return
            if trade_qty and 0 < exit_qty < trade_qty:
                log.info(
                    "paper.partial_exit_fill",
                    trade_id=trade_id,
                    symbol=fill.symbol,
                    fill_qty=exit_qty,
                    trade_qty=trade_qty,
                    price=fill.price,
                )
                return
            entry_px = float(trade.entry_price or 0.0)
            # Prefer the KNOWN position size for pnl (defends against an
            # over-/under-reported fill qty); fall back to the fill qty.
            qty = trade_qty or exit_qty
            sign = 1.0 if trade.side == "BUY" else -1.0
            pnl = (fill.price - entry_px) * qty * sign
            denom = entry_px * qty
            pnl_pct = (pnl / denom) if denom else 0.0
            # P.57 — DEMO exits carry a `leg` tag (stop_loss/take_profit).
            # Real-Alpaca bracket child-leg exits carry leg=None on a CHILD
            # order id → classify STOP/TARGET by which bracket level the
            # fill hit. A flipped-side fill on the PARENT id (max-hold /
            # manual close-all) stays "CLOSE".
            reason = {
                "take_profit": "TARGET",
                "stop_loss": "STOP",
            }.get(fill.leg or "", "")
            if not reason:
                if fill.order_id in self._leg_ids:
                    reason = self._infer_exit_reason(trade, fill.price)
                else:
                    reason = "CLOSE"
            exit_ts = fill.ts if isinstance(fill.ts, datetime) else datetime.now(UTC)
            exit_naive = (
                exit_ts.replace(tzinfo=None) if exit_ts.tzinfo else exit_ts
            )
            # P.98 B2 — measured EXIT slippage: the leg's real fill against
            # the row's own bracket level (STOP → stop_price, TARGET →
            # target_price), signed by the exit fill's side. A CLOSE has no
            # bracket reference → NULL here (executor.close() measures its
            # own closes against the pre-close quote mid).
            exit_slip_bps = self._adverse_bps(
                fill.side, self._bracket_exit_reference(trade, reason), fill.price
            )
            try:
                # P.102 — conditional: the Reconciler or close() may have
                # closed the row since the status check above (awaits between).
                closed_now = await close_trade_if_open(
                    self.trades,
                    trade_id,
                    exit_time=exit_naive,
                    exit_price=fill.price,
                    pnl=round(pnl, 2),
                    pnl_pct=pnl_pct,
                    reason=reason,
                    status="CLOSED",
                    sm_state="CLOSED",
                    exit_slippage_bps=exit_slip_bps,
                    realized_slippage_bps_round_trip=self._round_trip_bps(
                        getattr(trade, "slippage_bps", None), exit_slip_bps
                    ),
                )
            except Exception as e:
                log.warning("paper.close_persist_err", trade_id=trade_id, err=str(e))
                return
            self._forget_trade(trade_id, also=fill.order_id)
            if not closed_now:
                log.info("paper.exit_fill_row_already_closed", trade_id=trade_id)
                return
            if self.broadcaster is not None:
                self.broadcaster.publish(
                    "TRADES",
                    {
                        "id": trade_id,
                        "symbol": fill.symbol,
                        "exit_price": fill.price,
                        "pnl": round(pnl, 2),
                        "reason": reason,
                        "status": "CLOSED",
                        "event": "CLOSE",
                    },
                )
            log.info(
                "paper.closed",
                trade_id=trade_id,
                symbol=fill.symbol,
                exit_price=fill.price,
                pnl=round(pnl, 2),
                reason=reason,
            )
            await self._notify_close(trade_id)
            return

        # P.72 — ENTRY-path status guard (mirrors the exit-path guard above).
        # A marketable-limit entry can still be resting/PENDING_FILL when the
        # Reconciler runs; if no live position exists the Reconciler marks the
        # row CANCELED / NEVER_FILLED (reconciler.py Direction-2). The executor
        # and Reconciler are separate objects, so _order_index still maps the
        # order id -> trade_id; when the resting limit LATER fills, this
        # handle_fill would (without this guard) write entry_price + sm_state
        # ENTERED onto the CANCELED row, leaving an inconsistent
        # status=CANCELED / sm_state=ENTERED with a live, UNMANAGED broker
        # position whose stop/target fills then drop at the exit-path
        # `status != OPEN` guard → pnl/exit_price never booked, DailyLossBreaker
        # blind (the exact NULL-pnl class P.50/P.56/P.71 fought). Drop the fill;
        # the Reconciler's Direction-1 ingest records the real broker position.
        if trade.status != "OPEN":
            log.warning(
                "paper.entry_fill_for_nonopen_row_dropped",
                trade_id=trade_id,
                order_id=fill.order_id,
                status=trade.status,
                sm_state=getattr(trade, "sm_state", None),
            )
            self._forget_trade(trade_id, also=fill.order_id)
            return

        # Slippage in bps relative to signal price (or fill price for exits).
        if signal_price is not None and signal_price > 0:
            slip_bps = ((fill.price - signal_price) / signal_price) * 10_000
            if fill.side == "SELL":
                slip_bps = -slip_bps  # adverse on a sell = above signal price
            try:
                await self.slippage.insert(
                    symbol=fill.symbol,
                    signal_price=signal_price,
                    fill_price=fill.price,
                    slippage_bps=slip_bps,
                    trade_id=trade_id,
                )
            except Exception as e:
                log.warning("paper.slippage_persist_err", err=str(e))
            if abs(slip_bps) > SLIPPAGE_WARN_BPS:
                log.warning(
                    "paper.slippage_high",
                    symbol=fill.symbol,
                    signal_price=signal_price,
                    fill_price=fill.price,
                    slippage_bps=round(slip_bps, 2),
                    trade_id=trade_id,
                )

        # P.98 B2 — the ENTRY reference for the row's slippage_bps: the
        # caller's signal price when it gives one, else the row's own
        # INTENDED entry_price — set at submit and still intact while the
        # row is PENDING_FILL (this fill is about to overwrite it), the
        # exact reference the reconciler's P.82 recovery measures against.
        # Every production fanout passes signal_price=None, so before this
        # the row's slippage_bps was NULL on every real trade. A later
        # partial fill (row already ENTERED, entry_price now a fill price)
        # has no honest reference → the first measurement is kept.
        if signal_price is not None and signal_price > 0:
            entry_ref: float | None = float(signal_price)
        elif getattr(trade, "sm_state", None) == "PENDING_FILL":
            entry_ref = float(getattr(trade, "entry_price", 0) or 0.0)
        else:
            entry_ref = None
        entry_slip_bps = self._adverse_bps(fill.side, entry_ref, fill.price)

        # P.100 C7 — correct today's LIVE risk total to the REAL fill. The
        # gate and the counter both priced a worst-case entry (right at
        # decision time, an over-count afterwards); a day of good fills
        # would otherwise exhaust the daily risk budget on risk never taken.
        with contextlib.suppress(Exception):
            await self._true_up_live_risk(
                fill.order_id,
                float(fill.price),
                int(getattr(fill, "qty", 0) or 0),
                getattr(fill, "order_filled_qty", None),
            )

        # On entry fill, mark sm_state ENTERED.
        try:
            # P.102 — the order's blended average when the broker reports it:
            # with the stream live, each execution of a multi-fill entry lands
            # here, and the row is no longer PENDING_FILL for the Reconciler
            # to correct, so `fill.price` would leave the LAST execution's
            # price as the entry.
            _avg_px = getattr(fill, "order_filled_avg_price", None)
            _entry_fields: dict[str, Any] = {
                "entry_price": float(_avg_px) if _avg_px else fill.price,
                "sm_state": "ENTERED",
            }
            if entry_slip_bps is not None:
                _entry_fields["slippage_bps"] = entry_slip_bps
            # P.90 C2 — a PARTIAL entry (broker filled fewer shares than
            # intended) must correct the row's qty to the broker's
            # cumulative filled amount. The old behavior left the row at
            # the INTENDED qty, so a 300-of-1000 fill booked P&L as if
            # 1000 shares were held — overstating wins AND losses 3.3×
            # into the equity curve, the breaker, and the conviction
            # record. (order_filled_qty is cumulative, so later fills of
            # the same order monotonically correct it upward.)
            ofq = getattr(fill, "order_filled_qty", None)
            if ofq is not None and int(ofq) > 0:
                _row_qty = int(getattr(trade, "qty", 0) or 0)
                if int(ofq) != _row_qty:
                    _entry_fields["qty"] = int(ofq)
                    log.warning(
                        "paper.partial_entry_qty_corrected",
                        trade_id=trade_id,
                        intended=_row_qty,
                        filled=int(ofq),
                    )
            await self.trades.update_fields(trade_id, **_entry_fields)
        except Exception as e:
            log.warning("paper.update_on_fill_err", err=str(e))

        if self.broadcaster is not None:
            self.broadcaster.publish(
                "TRADES",
                {
                    "id": trade_id,
                    "symbol": fill.symbol,
                    "fill_price": fill.price,
                    "qty": fill.qty,
                    "ts": fill.ts.isoformat() if isinstance(fill.ts, datetime) else fill.ts,
                    "event": "FILL",
                },
            )
        log.info(
            "paper.fill",
            trade_id=trade_id,
            symbol=fill.symbol,
            qty=fill.qty,
            price=fill.price,
        )

    async def _handle_ambiguous_submit(
        self, plan: Any, levels: Any, coid: str, e: BrokerSubmitAmbiguous
    ) -> None:
        """P.100 review C21 — the order may be LIVE at the broker, unconfirmed.

        Book it as if it filled: count it against today's LIVE caps at the
        worst-case entry (an over-count is corrected by the reconciler's
        adoption and the next day's reset; an under-count lets a second real
        order through), and record it as an untracked order so the concurrent
        and exposure caps see it and the orchestrator refuses another entry on
        the symbol. Never re-submits.
        """
        qty = int(getattr(plan, "qty", 0) or 0)
        entry = float(getattr(plan, "entry_price", 0.0) or 0.0)
        notional = abs(qty * entry)
        log.critical(
            "paper.submit_outcome_unknown",
            symbol=plan.symbol,
            qty=qty,
            client_order_id=coid,
            note="booked conservatively; symbol blocked until the order resolves",
        )
        self.last_block_reasons = ["broker_submit_ambiguous"]
        if self.mode in ("LIVE", "PAPER"):
            self._note_untracked_order(f"coid:{coid}", plan.symbol, notional)
        if self.mode == "LIVE":
            await self._ensure_live_day_locked()
            self._live_trades_today += 1
            self._live_risk_today += abs(
                qty * (self.worst_case_entry(plan.side, entry) - float(levels.stop))
            )
            await self._persist_live_counters()
        await self._audit(
            "LIVE_SUBMIT_OUTCOME_UNKNOWN" if self.mode == "LIVE" else "SUBMIT_OUTCOME_UNKNOWN",
            {
                "symbol": plan.symbol,
                "side": plan.side,
                "qty": qty,
                "client_order_id": coid,
                "mode": self.mode,
                "note": (
                    "the order was sent but its answer was lost and the "
                    "follow-up lookup could not confirm it; counted against "
                    "today's caps and the symbol is blocked until the "
                    "reconciler adopts it or 15 minutes pass"
                ),
            },
        )
        return None

    #: How long after a timed-out close the broker is left alone before its
    #: order list is consulted. Two reconciler passes (30s each) plus margin:
    #: a close that did land is usually settled on the book by then.
    CLOSE_UNVERIFIED_HOLDOFF_S: float = 90.0

    async def _mark_close_unverified(
        self, trade: Any, err: BaseException, qty: int | None = None
    ) -> bool:
        """P.100 review C01 — a close timed out; its outcome is unknown.

        Re-sending it is how a bot sells shares it no longer owns (the
        operator's own, on a real account). Record it and stop; later close
        attempts consult the broker first.
        """
        tid = int(getattr(trade, "id", 0) or 0)
        self._close_unverified.setdefault(tid, datetime.now(UTC))
        self._record_close_meta(
            tid, qty if qty is not None else getattr(trade, "qty", None), None,
            symbol=getattr(trade, "symbol", None),
        )
        await self._persist_guards()
        log.error(
            "paper.close_outcome_unknown",
            trade_id=tid,
            symbol=getattr(trade, "symbol", None),
            qty=qty if qty is not None else getattr(trade, "qty", None),
            err_type=type(err).__name__,
        )
        await self._audit(
            "TRADE_CLOSE_OUTCOME_UNKNOWN",
            {
                "trade_id": tid,
                "symbol": getattr(trade, "symbol", None),
                "qty": getattr(trade, "qty", None),
                "mode": self.mode,
                "note": (
                    "the close was sent but its answer was lost; it will NOT "
                    "be re-sent until the broker's order list shows no close "
                    "for this position"
                ),
            },
        )
        return False

    async def _close_unverified_is_clear(self, trade: Any) -> bool:
        return await self.close_guard_verdict(trade) == "clear"

    async def close_guard_verdict(self, trade: Any) -> str:
        """P.100 verification V02 — "clear" / "refuse" / "finished".

        "finished": the broker shows a FILLED close for this position, so the
        row is closed from that order's own fill. Before this, a close that
        timed out but filled refused forever when other shares kept the
        symbol's position alive (the reconciler cannot close such a row), so
        the row held a LIVE slot and blocked the symbol indefinitely.

        True-only-when-clear semantics below are unchanged:
        a previously timed-out close provably did NOT land.

        Evidence required: the hold-off has passed AND the broker's own order
        list, from just before the timeout, holds no live or filled order that
        could be that close (same symbol, closing side, same qty). Anything
        else — the lookup failing, no lookup available — keeps refusing. The
        row staying OPEN is loud and recoverable; a second close is neither.

        P.101 review 5 — a close whose order id is known is read directly
        (no hold-off, no order list). A close without one is looked for in
        the broker's order list for its symbol, walked oldest first until the
        window ends; a list that cannot be read to its end is not proof. A
        filled close finishes the row only when it and any bracket-leg fills
        add up to exactly the row's qty.

        P.101 review 6 — a close without an id is matched only against
        orders sent around the time it was recorded, never against an id
        another row's close or entry owns. A match that is not one of this
        install's own recorded closes (another holder's sale on a shared
        account, the operator's own) closes the row only when the broker's
        position shows this row's shares gone; otherwise the guard refuses.
        """
        await self.hydrate_guards()
        tid = int(getattr(trade, "id", 0) or 0)
        if self._guards_key() is not None and not self._guards_loaded:
            # P.101 review 7 — the stored guards could not be read, so "no
            # guard in memory" is not evidence the row carries none.
            log.warning("paper.close_guard_unread", trade_id=tid)
            return "refuse"
        at = self._close_unverified.get(tid)
        if at is None:
            return "clear"
        symbol = str(getattr(trade, "symbol", "") or "")
        close_side = "SELL" if str(getattr(trade, "side", "BUY")).upper() == "BUY" else "BUY"
        row_qty = int(getattr(trade, "qty", 0) or 0)
        # P.101 review 5 — settle each guarded close on what it was: its own
        # order when the id is known, else the qty it was sent for. A guard
        # from before this build has neither and matches the row's qty.
        entries = [dict(e) for e in self._close_unverified_meta.get(tid, [])]
        if not entries:
            entries = [{"qty": None, "order_id": None}]
        get_order = getattr(self.alpaca, "get_order", None)
        filled_qty = 0.0
        filled_value = 0.0
        # Fills matched only by symbol, side and qty (not provably ours).
        unproven_qty = 0.0
        found_ids: list[str] = []
        settled_ids: set[str] = set()
        unknown: list[dict[str, Any]] = []
        for e in entries:
            oid = e.get("order_id")
            if not oid or get_order is None:
                unknown.append(e)
                continue
            try:
                ref = await get_order(str(oid))
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                log.warning(
                    "paper.close_unverified_order_read_err",
                    trade_id=tid, order_id=str(oid), err=str(err),
                )
                return "refuse"
            kind, q, fp = self._close_order_state(ref, e.get("qty"))
            settled_ids.add(str(oid))
            if kind == "none":
                continue
            if kind != "filled":
                self._log_guarded_close(tid, trade, ref, kind, e.get("qty"))
                return "refuse"
            filled_qty += q
            filled_value += q * fp
            found_ids.append(str(oid))
        if unknown:
            age = (datetime.now(UTC) - at).total_seconds()
            if age < self.CLOSE_UNVERIFIED_HOLDOFF_S:
                log.info("paper.close_unverified_holdoff", trade_id=tid, age_s=round(age, 1))
                return "refuse"
            stamps = [self._meta_at(e, at) for e in unknown]
            start = min([at, *stamps]) - timedelta(seconds=self.GUARD_MATCH_BEFORE_S)
            orders = await self._orders_since(symbol, start)
            if orders is None:
                return "refuse"
            own_ids = await self._own_close_ids()
            elsewhere = self._ids_owned_elsewhere(tid)
            entered = self._aware(getattr(trade, "entry_time", None))
            claimed = set(settled_ids)
            for e, e_at in zip(unknown, stamps, strict=True):
                want = e.get("qty") or row_qty
                lo = e_at - timedelta(seconds=self.GUARD_MATCH_BEFORE_S)
                hi = e_at + timedelta(seconds=self.GUARD_MATCH_AFTER_S)
                ours: list[tuple[Any, str, str, float, float]] = []
                others: list[tuple[Any, str, str, float, float]] = []
                for o in orders:
                    oid = str(getattr(o, "id", "") or "")
                    if oid and (oid in claimed or oid in elsewhere):
                        continue  # another row's close or order
                    if str(getattr(o, "symbol", "")) != symbol:
                        continue
                    if str(getattr(o, "side", "")).upper() != close_side:
                        continue
                    try:
                        if int(float(getattr(o, "qty", 0) or 0)) != int(want):
                            continue
                    except (TypeError, ValueError):
                        continue
                    sub = self._aware(getattr(o, "submitted_at", None))
                    if sub is not None:
                        if sub < lo or sub > hi:
                            continue  # not sent around the time this close was
                        if entered is not None and sub < entered - timedelta(
                            seconds=self.GUARD_ENTRY_SKEW_S
                        ):
                            continue  # before this row existed
                    kind, q, fp = self._close_order_state(o, want)
                    if kind == "none":
                        continue  # ended with no fill: not this position's close
                    (ours if oid and oid in own_ids else others).append(
                        (o, oid, kind, q, fp)
                    )
                pick = ours or others
                if not pick:
                    continue
                if len(pick) > 1:
                    log.error(
                        "paper.close_unverified_ambiguous_match",
                        trade_id=tid,
                        symbol=symbol,
                        qty=want,
                        order_ids=[p[1] for p in pick],
                        note="more than one order could be this close - not re-sending, not closing the row",
                    )
                    return "refuse"
                o, oid, kind, q, fp = pick[0]
                if oid:
                    claimed.add(oid)
                if kind != "filled":
                    self._log_guarded_close(tid, trade, o, kind, want)
                    return "refuse"
                filled_qty += q
                filled_value += q * fp
                if oid:
                    found_ids.append(oid)
                if not ours:
                    unproven_qty += q
        if filled_qty > 0:
            total = filled_qty
            value = filled_value
            legs = await self.settled_exit_legs(trade, wait=False)
            if legs is None:
                return "refuse"
            exited, leg_px = legs
            if exited > 0:
                if leg_px is None:
                    return "refuse"
                total += exited
                value += exited * leg_px
            if int(round(total)) != row_qty:
                # A close filled, but not for exactly what this row holds (the
                # row grew after it was sent, or more than one close landed).
                # Closing the row from it, or sending another, would be wrong.
                log.error(
                    "paper.close_unverified_fill_mismatch",
                    trade_id=tid,
                    symbol=symbol,
                    filled=total,
                    qty=row_qty,
                    order_ids=found_ids,
                    note="a close filled for a different qty than this row holds - not re-sending",
                )
                return "refuse"
            if unproven_qty > 0:
                held = await self._position_holds(symbol, trade, unproven_qty)
                if held is not False:
                    log.error(
                        "paper.close_unverified_match_unproven",
                        trade_id=tid,
                        symbol=symbol,
                        qty=unproven_qty,
                        order_ids=found_ids,
                        position=("unreadable" if held is None else "still_held"),
                        note=(
                            "a filled close matches only on symbol, side and qty, and the "
                            "position does not show this row's shares gone - it may be "
                            "another holder's sale; not closing the row, not re-sending"
                        ),
                    )
                    return "refuse"
            if await self._finish_from_found_close(
                trade, None, value / total, order_ids=found_ids
            ):
                return "finished"
            return "refuse"
        self._drop_guard(tid)
        await self._persist_guards()
        log.warning(
            "paper.close_unverified_cleared",
            trade_id=tid,
            note="the broker holds no close for this position - re-sending is safe",
        )
        return "clear"

    _TERMINAL_CLOSE_STATUSES = frozenset(
        {"canceled", "cancelled", "rejected", "expired", "done_for_day"}
    )

    @classmethod
    def _close_order_state(cls, o: Any, want_qty: Any) -> tuple[str, float, float]:
        """("none" | "partial_ended" | "filled" | "working", filled qty,
        fill price) for a close order."""
        status = str(getattr(o, "status", "") or "").lower()
        try:
            fq = float(getattr(o, "filled_qty", 0) or 0)
            fp = float(getattr(o, "filled_avg_price", 0) or 0)
        except (TypeError, ValueError):
            fq, fp = 0.0, 0.0
        try:
            oq = float(getattr(o, "qty", None) or want_qty or 0)
        except (TypeError, ValueError):
            oq = 0.0
        if status in cls._TERMINAL_CLOSE_STATUSES:
            return ("partial_ended" if (fq > 0 or fp > 0) else "none", fq, fp)
        if fp > 0 and (status in ("filled", "closed") or (oq > 0 and fq >= oq)):
            return ("filled", fq if fq > 0 else oq, fp)
        return ("working", fq, fp)

    def _log_guarded_close(
        self, tid: int, trade: Any, o: Any, kind: str, qty: Any
    ) -> None:
        if kind == "partial_ended":
            # Part of the position was sold and the order then ended.
            # Re-sending the full row qty would sell shares this row no
            # longer holds; keep refusing and leave the row OPEN.
            log.error(
                "paper.close_unverified_partial_found",
                trade_id=tid,
                symbol=getattr(trade, "symbol", None),
                order_id=str(getattr(o, "id", "")),
                status=getattr(o, "status", None),
                filled_qty=getattr(o, "filled_qty", None),
                qty=qty,
                note="a close filled part of this position and then ended - not re-sending",
            )
            return
        log.error(
            "paper.close_unverified_order_found",
            trade_id=tid,
            symbol=getattr(trade, "symbol", None),
            order_id=str(getattr(o, "id", "")),
            status=getattr(o, "status", None),
            note="a matching close exists at the broker - not re-sending",
        )

    #: Orders per page, and at most this many pages, when the guard looks
    #: for a close without an order id.
    GUARD_LOOKUP_PAGE: int = 500
    GUARD_LOOKUP_MAX_PAGES: int = 20
    #: A close without an order id is matched only against orders sent
    #: this long before / after it was recorded (the call's own 20s
    #: timeout plus margin for clock skew), and never against an order
    #: sent more than GUARD_ENTRY_SKEW_S before the row's entry.
    GUARD_MATCH_BEFORE_S: float = 120.0
    GUARD_MATCH_AFTER_S: float = 120.0
    GUARD_ENTRY_SKEW_S: float = 60.0

    @staticmethod
    def _aware(value: Any) -> datetime | None:
        if isinstance(value, str) and value:
            try:
                value = datetime.fromisoformat(value)
            except ValueError:
                return None
        if not isinstance(value, datetime):
            return None
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)

    def _meta_at(self, entry: dict[str, Any], fallback: datetime) -> datetime:
        return self._aware(entry.get("at")) or fallback

    async def _own_close_ids(self) -> set[str]:
        """Close order ids this install's broker client recorded as its own
        (a close it sent, or one that came back late), including the set the
        reconciler keeps across restarts."""
        ids: set[str] = set()
        try:
            ids |= {str(x) for x in (getattr(self.alpaca, "liquidation_order_ids", None) or ())}
        except TypeError:
            pass
        repo = self._engine_state_repo
        if repo is not None:
            try:
                stored = await repo.get("reconciler_liquidation_order_ids")
                if isinstance(stored, list):
                    ids |= {str(x) for x in stored if x}
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — the in-memory set still counts
                pass
        return ids

    def _ids_owned_elsewhere(self, tid: int) -> set[str]:
        """Order ids that belong to another trade: its guarded or settled
        closes, and its entry and bracket orders."""
        out = {oid for oid, owner in self._settled_close_ids.items() if owner != tid}
        for other, entries in self._close_unverified_meta.items():
            if other != tid:
                out.update(str(e["order_id"]) for e in entries if e.get("order_id"))
        for other, owned in self._trade_order_ids.items():
            if other != tid:
                out.update(str(x) for x in owned)
        return out

    async def _position_holds(self, symbol: str, trade: Any, qty: float) -> bool | None:
        """True when the broker's position on ``symbol``, in this row's
        direction, still holds at least ``qty`` shares (so a close of them
        cannot be shown to have landed); False when it does not; None when
        the positions cannot be read."""
        lister = getattr(self.alpaca, "list_positions", None)
        if lister is None:
            return None
        try:
            positions = list(await lister() or [])
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("paper.close_unverified_positions_err", symbol=symbol, err=str(e))
            return None
        held = 0.0
        for p in positions:
            if str(getattr(p, "symbol", "") or "") != symbol:
                continue
            try:
                held += float(getattr(p, "qty", 0) or 0)
            except (TypeError, ValueError):
                return None
        direction = 1.0 if str(getattr(trade, "side", "BUY")).upper() == "BUY" else -1.0
        return max(0.0, held * direction) + 1e-9 >= float(qty)

    async def _orders_since(self, symbol: str, after: datetime) -> list[Any] | None:
        """Every order on ``symbol`` submitted after ``after``, oldest first,
        or None when the list cannot be read to its end. A newest-first page
        of the whole account (the old read) hid an earlier close once enough
        later orders existed, and "no match" then read as proof."""
        lister = getattr(self.alpaca, "list_orders", None)
        if lister is None:
            return None
        page_size = int(self.GUARD_LOOKUP_PAGE)
        seen: dict[str, Any] = {}
        cursor = after
        for page_no in range(max(1, int(self.GUARD_LOOKUP_MAX_PAGES))):
            try:
                page = await lister(
                    status="all", limit=page_size, after=cursor,
                    symbols=[symbol], direction="asc",
                )
            except TypeError:
                if page_no:
                    return None
                return await self._orders_single_page(lister, symbol, after)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("paper.close_unverified_lookup_err", symbol=symbol, err=str(e))
                return None
            page = list(page or [])
            fresh = 0
            for o in page:
                key = str(getattr(o, "id", "") or "") or f"_{id(o)}"
                if key not in seen:
                    seen[key] = o
                    fresh += 1
            if len(page) < page_size:
                return list(seen.values())
            stamps = [
                s for s in (getattr(o, "submitted_at", None) for o in page)
                if isinstance(s, datetime)
            ]
            nxt = (max(stamps) - timedelta(milliseconds=1)) if stamps else None
            if not fresh or nxt is None or (cursor is not None and nxt <= cursor):
                log.error("paper.close_unverified_lookup_stalled", symbol=symbol)
                return None
            cursor = nxt
        log.error(
            "paper.close_unverified_lookup_too_long",
            symbol=symbol,
            pages=self.GUARD_LOOKUP_MAX_PAGES,
        )
        return None

    async def _orders_single_page(
        self, lister: Any, symbol: str, after: datetime
    ) -> list[Any] | None:
        """A broker whose order list takes no symbol or direction: one page,
        and a full page is not proof of anything."""
        page_size = int(self.GUARD_LOOKUP_PAGE)
        try:
            orders = list(await lister(status="all", limit=page_size, after=after) or [])
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("paper.close_unverified_lookup_err", symbol=symbol, err=str(e))
            return None
        if len(orders) >= page_size:
            log.error(
                "paper.close_unverified_lookup_truncated",
                symbol=symbol,
                orders=len(orders),
                note="the order list may be cut off - not proof that no close landed",
            )
            return None
        return orders

    async def _finish_from_found_close(
        self, trade: Any, order: Any, fill_px: float, *, order_ids: list[str] | None = None
    ) -> bool:
        """Close the row from a FILLED close order found at the broker."""
        tid = int(getattr(trade, "id", 0) or 0)
        entry_px = float(getattr(trade, "entry_price", 0.0) or 0.0)
        qty = int(getattr(trade, "qty", 0) or 0)
        sign = 1.0 if str(getattr(trade, "side", "BUY")).upper() == "BUY" else -1.0
        pnl = (fill_px - entry_px) * qty * sign
        denom = entry_px * qty
        ids = [str(i) for i in (order_ids or []) if i]
        if not ids and order is not None and getattr(order, "id", None):
            ids = [str(order.id)]
        oid = ",".join(ids)
        try:
            # P.101 review 6 — conditional. The verdict awaits several broker
            # reads (and the kill switch passes a row read at the start of the
            # press), so the reconciler or a stream fill may have closed the
            # row meanwhile; overwriting it fanned the close out twice.
            closed_now = await close_trade_if_open(
                self.trades,
                tid,
                exit_time=datetime.now(UTC).replace(tzinfo=None),
                exit_price=fill_px,
                pnl=round(pnl, 2),
                pnl_pct=(pnl / denom) if denom else 0.0,
                reason="CLOSE_OUTCOME_RECOVERED",
                status="CLOSED",
                sm_state="CLOSED",
            )
        except Exception as e:  # noqa: BLE001
            log.warning("paper.close_recovered_persist_err", trade_id=tid, err=str(e))
            return False
        # The close is ours: the reconciler must not ingest it as external.
        _note = getattr(self.alpaca, "_note_liquidation_order", None)
        if callable(_note):
            for _one in ids:
                try:
                    _note(_one)
                except Exception:  # noqa: BLE001
                    pass
        if not closed_now:
            # Already closed by another path: nothing to send, nothing to
            # announce. The verdict stays "finished".
            log.info("paper.close_recovered_row_already_closed", trade_id=tid)
            self._forget_trade(tid)
            await self._persist_guards()
            return True
        log.warning(
            "paper.close_outcome_recovered",
            trade_id=tid,
            symbol=getattr(trade, "symbol", None),
            order_id=oid,
            fill_price=fill_px,
        )
        await self._audit(
            "TRADE_CLOSE_OUTCOME_RECOVERED",
            {
                "trade_id": tid,
                "symbol": getattr(trade, "symbol", None),
                "qty": qty,
                "order_id": oid,
                "exit_price": fill_px,
                "pnl": round(pnl, 2),
                "note": (
                    "a close whose answer had been lost is filled at the "
                    "broker; the row is closed from that fill"
                ),
            },
        )
        if self.broadcaster is not None:
            with contextlib.suppress(Exception):
                self.broadcaster.publish(
                    "TRADES",
                    {
                        "id": tid,
                        "symbol": getattr(trade, "symbol", None),
                        "exit_price": fill_px,
                        "pnl": round(pnl, 2),
                        "reason": "CLOSE_OUTCOME_RECOVERED",
                        "status": "CLOSED",
                        "event": "CLOSE",
                    },
                )
        self._forget_trade(tid)
        await self._persist_guards()
        await self._notify_close(tid)
        return True

    async def close(self, trade_id: int, *, reason: str = "MANUAL") -> bool:
        """Force-close a position via Alpaca then mark CLOSED in DB.

        P.101 review 5 — one close per trade at a time. A second close of a
        trade whose close is still running (a double click, a stalled tick's
        sweep, the kill switch) returns False without sending anything: both
        passed the OPEN and guard checks, and both sent the row's qty."""
        if not self.try_claim_close(trade_id):
            log.warning("paper.close_already_in_flight", trade_id=trade_id, reason=reason)
            return False
        try:
            return await self._close_claimed(trade_id, reason=reason)
        finally:
            self.release_close(trade_id)

    def _records_closes(self) -> bool:
        return str(self.mode or "").upper() in ("PAPER", "LIVE")

    async def _send_close(self, trade_id: int, symbol: str, qty: int | None) -> Any:
        """P.101 review 5 — send a close and guard it the moment the broker
        answers, before anything else can fail. An accepted close that was not
        recorded (a row write that raised, a cancellation while its fill was
        read back) was sent again by the next sweep. A close cancelled while at
        the broker may have landed, so it is guarded too."""
        try:
            order = await self.alpaca.close_position(symbol, qty=qty)
        except asyncio.CancelledError:
            if self._records_closes():
                self.note_close_in_flight(trade_id, qty=qty, symbol=symbol)
            raise
        if self._records_closes():
            oid = str(getattr(order, "id", "") or "") or None
            self._close_unverified.setdefault(int(trade_id), datetime.now(UTC))
            self._record_close_meta(int(trade_id), qty, oid, symbol=symbol)
            try:
                await self._persist_guards()
            except Exception as e:  # noqa: BLE001 — never turns an accepted close into a refused one
                log.warning("paper.close_guard_persist_err", trade_id=trade_id, err=str(e))
        return order

    async def _close_residual_on_stop(
        self, trade_id: int, trade: Any, full_qty: int
    ) -> None:
        """P.101 review 6 — stop() arrived after this close cancelled the
        row's bracket legs, so the position has no stop and no target.
        Send what the legs have not sold, if that can be read right now,
        and guard it whatever the answer. Every wait after the cancels
        goes through here; before, only one of them did, and a stop during
        the others left the legs cancelled with nothing sent and nothing
        logged."""
        symbol = getattr(trade, "symbol", None)
        try:
            now = await self.settled_exit_legs(trade, wait=False)
        except (asyncio.CancelledError, Exception):  # noqa: BLE001 — nothing readable
            now = None
        left = (full_qty - now[0]) if now is not None else 0
        if now is None or not (left > 0 or not full_qty):
            log.error(
                "paper.close_retry_skipped_on_stop",
                trade_id=trade_id,
                symbol=symbol,
                note="the legs could not be read, are still working or sold the rest - no close sent",
            )
            return
        try:
            await self._send_close(trade_id, symbol, left or None)
        except BrokerCallTimeout as e:
            # The close may have landed: guard it before honouring the stop.
            if self._records_closes():
                self.note_close_in_flight(trade_id, qty=left or None, symbol=symbol)
                with contextlib.suppress(Exception):
                    await self._persist_guards()
            log.error(
                "paper.close_outcome_unknown_on_stop",
                trade_id=trade_id, symbol=symbol, qty=left or None, err_type=type(e).__name__,
            )
        except asyncio.CancelledError:
            pass  # _send_close guarded it
        except Exception as e:  # noqa: BLE001 — the broker refused: nothing landed
            log.error(
                "paper.close_retry_on_stop_failed",
                trade_id=trade_id, symbol=symbol, err=str(e),
            )

    async def _close_claimed(self, trade_id: int, *, reason: str) -> bool:
        trade = await self.trades.get(trade_id)
        if trade is None or trade.status != "OPEN":
            if self._drop_guard(trade_id):
                await self._persist_guards()
            return False
        # P.101 review 6 — a guard the previous process left must be seen
        # before anything is sent, even if the boot read failed.
        await self.hydrate_guards()
        if (
            self._guards_key() is not None
            and not self._guards_loaded
            # P.101 review 8 — except for a never-filled entry: its branch
            # below cancels the ENTRY and sends no sell, so no stored guard
            # can make it a second close. Refused here, the GTC entry the EOD
            # or max-hold sweep was killing kept working and could fill.
            and getattr(trade, "sm_state", None) != "PENDING_FILL"
        ):
            # P.101 review 7 — and if this read fails too, send nothing: a
            # guard the store holds cannot be ruled out. Nothing is cancelled
            # yet, so the legs keep protecting the position and the next
            # sweep retries; a second close of a close that filled is not
            # recoverable.
            log.error(
                "paper.close_refused_guards_unread",
                trade_id=trade_id,
                reason=reason,
                note="the stored close guards could not be read - nothing sent; retried next sweep",
            )
            await self._audit_guards_unread(
                "_guards_unread_audit_day",
                "CLOSE_GUARDS_UNREADABLE",
                {
                    "mode": self.mode,
                    "trade_id": trade_id,
                    "reason": reason,
                    "note": (
                        "closes are held until the saved close guards can "
                        "be read; bracket stops and targets stay working"
                    ),
                },
            )
            return False
        if trade_id in self._close_unverified:
            _verdict = await self.close_guard_verdict(trade)
            if _verdict == "finished":
                return True
            if _verdict != "clear":
                return False
        if self._is_foreign_demo_row(trade):
            return await self._finish_foreign_demo_row(trade_id, trade)
        # P.71 — a never-filled entry (a marketable-limit that never crossed,
        # so `sm_state` is still PENDING_FILL) has NO real position. Force-
        # closing it (max-hold / manual) must NOT fabricate an exit pnl against
        # the intended entry price — mark it CANCELED (it never opened). Only
        # trades that actually ENTERED get an exit mark below. (The resting
        # bracket is tif="day" and expires at the close; the reconciler /
        # kill-switch handle any stray order.)
        if getattr(trade, "sm_state", None) == "PENDING_FILL":
            # P.99 INC-2 — with a broker that can cancel AND read one order,
            # the row is finished only on broker proof (see
            # `_cancel_pending_entry`). The block below is the earlier path,
            # kept for brokers without those calls (DEMO fakes).
            await self._ensure_trade_indexed(trade)
            if (
                getattr(self.alpaca, "cancel_order", None) is not None
                and getattr(self.alpaca, "get_order", None) is not None
                and getattr(trade, "alpaca_order_id", None)
            ):
                return await self._cancel_pending_entry(trade_id, trade)
            # P.90 B5 — actually CANCEL the resting entry order at the
            # broker before marking the row CANCELED. Relying on day-TIF
            # expiry left a zombie door open: a still-working entry could
            # fill AFTER the row was terminal (handle_fill drops the fill,
            # the reconciler skips the known order id) → a live broker
            # position with no managed book row — the phantom-position
            # class through a different door. With P.90's GTC entries the
            # order would never even expire.
            cancel = getattr(self.alpaca, "cancel_order", None)
            if cancel is not None:
                for oid in list(self._trade_order_ids.get(trade_id, ())):
                    try:
                        await cancel(str(oid))
                    except Exception:
                        pass
            # P.90 review — fill-vs-cancel race: a resting entry near the
            # touch can FILL at the broker moments before the cancel lands
            # (the EOD flatten sweeps PENDING_FILL rows in the last 10
            # minutes — exactly when closing-auction volatility fills
            # resting limits). The cancel is then rejected (swallowed
            # above), and stamping CANCELED/NEVER_FILLED here would put a
            # LIVE broker position behind a terminal row — the phantom
            # class this very block exists to prevent. Re-check the entry
            # order after the cancel attempt: any fill activity → leave
            # the row PENDING_FILL for the reconciler's entry-fill
            # recovery to finalize (it runs within ~30s).
            get_order = getattr(self.alpaca, "get_order", None)
            entry_oid = str(getattr(trade, "alpaca_order_id", "") or "")
            if get_order is not None and entry_oid:
                try:
                    ref = await get_order(entry_oid)
                    _st = str(getattr(ref, "status", "") or "").lower()
                    if (
                        float(getattr(ref, "filled_qty", 0) or 0) > 0
                        or (getattr(ref, "filled_avg_price", None) or 0) > 0
                        or _st in ("filled", "partially_filled")
                    ):
                        log.warning(
                            "paper.cancel_lost_race_to_fill",
                            trade_id=trade_id,
                            symbol=getattr(trade, "symbol", None),
                            order=entry_oid,
                        )
                        return False
                except Exception as e:
                    # Status unknowable — proceed with the CANCELED stamp
                    # (legacy behavior); the reconciler's Direction-3
                    # readoption is the backstop if it actually filled.
                    log.warning(
                        "paper.cancel_race_check_err",
                        trade_id=trade_id,
                        err=str(e),
                    )
            try:
                await self.trades.update_fields(
                    trade_id,
                    status="CANCELED",
                    reason="NEVER_FILLED",
                    exit_time=datetime.now(UTC).replace(tzinfo=None),
                    sm_state="CANCELED",
                )
            except Exception as e:
                log.warning("paper.close_never_filled_err", trade_id=trade_id, err=str(e))
                return False
            self._forget_trade(trade_id)
            return True
        # P.56 — capture the close order's fill price so PAPER/LIVE
        # closes record a real pnl. (Before this, PAPER closes fell to
        # the bare stamp below — status CLOSED but pnl/exit_price NULL,
        # which made the dashboard P&L read 0 with a blank graph and
        # blinded the DailyLossBreaker to realized losses.)
        close_fill_px: float | None = None
        close_order: Any | None = None
        # P.98 B2 — capture the exit REFERENCE before anything is sent to
        # the broker: a two-sided FRESH quote mid, else the last ring
        # close, else None (the exit slippage then stays NULL — never a
        # fabricated reference). P.98 review2 [C3] — read ONLY via the
        # broker's breaker-NEUTRAL, time-bounded `peek_quote`: the old
        # `get_quote` read could open the shared REST breaker and get the
        # cancels + close_position below refused, blocking the exit.
        close_ref, ref_quote = await self._close_reference(trade.symbol)
        # P.90 C4 — cancel THIS trade's own resting orders FIRST. The
        # bracket's child legs HOLD the shares, so a close_position against
        # a still-bracketed position is a GUARANTEED first-call reject
        # (Alpaca 40310000 "insufficient qty available") — a wasted round
        # trip that also strikes the REST circuit breaker. Releasing the
        # shares up front makes the first close the one that succeeds.
        # (With P.90's GTC legs this is also REQUIRED — GTC legs never
        # expire on their own.)
        # P.99 INC-3 — a trade this process never indexed (re-adopted by the
        # reconciler, or its legs unread at boot) learns its legs first, or
        # the cancels below release nothing.
        await self._ensure_trade_indexed(trade)
        _full_qty = int(getattr(trade, "qty", 0) or 0)
        cancel = getattr(self.alpaca, "cancel_order", None)
        accepted_cancels = 0
        if cancel is not None:
            try:
                for oid in list(self._trade_order_ids.get(trade_id, ())):
                    try:
                        await cancel(str(oid))
                        accepted_cancels += 1
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        pass
            except asyncio.CancelledError:
                if accepted_cancels:
                    await self._close_residual_on_stop(trade_id, trade, _full_qty)
                raise
        # P.90 A4 — always close THIS trade's qty, never the whole symbol
        # position: on the shared paper account `close_position(symbol)`
        # without qty would also sell ANOTHER install's shares of the same
        # symbol (and book the whole fill against our row).
        # P.101 review 5 — and only the part the bracket legs have not already
        # sold. The legs were just cancelled; wait (bounded) until none can
        # fill any more, so the count is final before anything is sent.
        try:
            _legs = await self.settled_exit_legs(trade)
        except asyncio.CancelledError:
            await self._close_residual_on_stop(trade_id, trade, _full_qty)
            raise
        if _legs is None:
            log.warning(
                "paper.close_waiting_for_legs",
                trade_id=trade_id,
                symbol=trade.symbol,
                note="the bracket legs could not be read as settled - nothing sent; retried next sweep",
            )
            return False
        _exited, _leg_px = _legs
        if _full_qty > 0 and _exited >= _full_qty:
            if _exited > _full_qty:
                log.error(
                    "paper.close_legs_sold_more_than_the_row",
                    trade_id=trade_id, symbol=trade.symbol, exited=_exited, qty=_full_qty,
                )
                return False
            return await self._finish_from_leg_fills(trade, _exited, _leg_px)
        _close_qty = (_full_qty - _exited) or None
        try:
            close_order = await self._send_close(trade_id, trade.symbol, _close_qty)
        except Exception as e:
            log.warning(
                "paper.close_alpaca_err", trade_id=trade_id, err=str(e)
            )
            if (
                self.mode == "DEMO"
                and isinstance(e, ValueError)
                and "no open virtual position" in str(e)
            ):
                return await self._finish_lost_demo_position(trade_id)
            # P.100 review C01 — a timed-out close may have FILLED. The retry
            # below is for a close the broker REFUSED; sending it again here
            # would sell the same qty twice.
            if isinstance(e, BrokerCallTimeout):
                return await self._mark_close_unverified(trade, e, qty=_close_qty)
            # P.99 INC-1 — refused only because the shares are still held by
            # legs whose cancels were accepted but have not settled yet: wait
            # for them (bounded) so the one retry below is not refused the
            # same way.
            if accepted_cancels and _is_held_qty_reject(e, require_403=False):
                try:
                    await self._await_legs_released(trade_id, trade)
                except asyncio.CancelledError:
                    # P.99 review — stop() arrived during the wait. The legs
                    # are already cancelled, so the position has no stop or
                    # target: send the one retry before honouring the cancel.
                    # P.101 review 5/6 — only for what the legs have not sold,
                    # only when that can be read, and guarded if it times out.
                    await self._close_residual_on_stop(trade_id, trade, _full_qty)
                    raise
            # P.101 review 5 — the legs may have sold more while the close was
            # refused ("filled" counts as released above): count them again.
            try:
                _legs = await self.settled_exit_legs(trade)
            except asyncio.CancelledError:
                await self._close_residual_on_stop(trade_id, trade, _full_qty)
                raise
            if _legs is None:
                return False
            _exited, _leg_px = _legs
            if _full_qty > 0 and _exited >= _full_qty:
                if _exited > _full_qty:
                    return False
                return await self._finish_from_leg_fills(trade, _exited, _leg_px)
            _close_qty = (_full_qty - _exited) or None
            # P.89 — the close was REJECTED. Retry ONCE (covers a cancel
            # that hadn't settled broker-side when the first close hit).
            try:
                close_order = await self._send_close(trade_id, trade.symbol, _close_qty)
            except Exception as e2:
                if isinstance(e2, BrokerCallTimeout):
                    return await self._mark_close_unverified(trade, e2, qty=_close_qty)
                # P.89 — THE phantom-close fix: the broker never received a
                # sell, so persisting CLOSED here would leave a live,
                # unmanaged position behind a closed book row (a LUNR
                # position sat naked for 9 days and ate a −14% gap this
                # way). Keep the row OPEN — the max-hold sweep retries
                # every tick until the close actually executes.
                log.error(
                    "paper.close_failed_row_stays_open",
                    trade_id=trade_id,
                    symbol=trade.symbol,
                    err=str(e2),
                )
                return False
        fap = getattr(close_order, "filled_avg_price", None)
        if fap is not None and float(fap) > 0:
            close_fill_px = float(fap)
        if close_fill_px is None:
            # P.98 review 3 — the close was ACCEPTED; read its real fill back
            # (bounded, best-effort) instead of settling for the quote mark.
            close_fill_px = await self._await_close_fill(
                close_order, trade, want_qty=_close_qty
            )
        # P.50.E1 — in DEMO close_position emits the exit fill
        # synchronously and handle_fill closes the row with computed
        # pnl + exit_price. Only fall back here if the row is still OPEN.
        refreshed = await self.trades.get(trade_id)
        if refreshed is not None and refreshed.status != "OPEN":
            # P.98 B2 — the row closed while the close was in flight (a
            # synchronous DEMO fill, or a reconciler pass). Measure ONLY the
            # close order's own broker fill against the pre-close reference
            # (P.98 review2 [C5]): the row's exit_price may be a quote mark.
            await self._persist_close_slippage(
                refreshed,
                reference=close_ref,
                fill_px=close_fill_px,
            )
            self._forget_trade(trade_id)
            return True

        # P.56 — resolve an exit price: close-order fill → live quote mid.
        # P.57 — a FRESH quote (< 120s) is a real mark. P.71 — when neither the
        # close-fill nor a fresh quote resolves, use the STALE quote mid as a
        # last-resort ESTIMATED mark (flagged `_EST`) rather than leaving pnl
        # NULL — a best-available mark beats silently under-counting realized
        # P&L (the recurring "trades close with NULL pnl" bug). Only when even a
        # stale mid is unavailable does pnl stay NULL (logged).
        exit_px = close_fill_px
        estimated = False
        if exit_px is None:
            try:
                # P.98 review2 [C3] — a healthy close already peeked a fresh
                # two-sided quote just before sending: reuse it (one quote read
                # per close). Otherwise read the broker quote as before.
                q = (
                    ref_quote
                    if ref_quote is not None
                    else await self.alpaca.get_quote(trade.symbol)
                )
                # P.71 — require a TWO-SIDED book. A one-sided quote's `mid`
                # is HALF the true value (bid or ask == 0), so using it would
                # fabricate a ~50%-off pnl that feeds the DailyLossBreaker.
                if q is not None and q.two_sided:
                    exit_px = float(q.mid)
                    estimated = not q.is_fresh()
            except Exception:
                pass

        # P.101 review 5 — part of the row went out through a bracket leg:
        # book the whole row at the blended price of both parts.
        if exit_px is not None and 0 < _exited < _full_qty:
            if _leg_px is None:
                estimated = True
            else:
                exit_px = (
                    _exited * _leg_px + (_full_qty - _exited) * exit_px
                ) / _full_qty
        fields: dict[str, Any] = {
            "exit_time": datetime.now(UTC).replace(tzinfo=None),
            "reason": f"{reason}_EST" if estimated else reason,
            "status": "CLOSED",
            "sm_state": "CLOSED",
        }
        if exit_px is not None:
            entry_px = float(trade.entry_price or 0.0)
            qty = int(trade.qty or 0)
            sign = 1.0 if trade.side == "BUY" else -1.0
            pnl = (exit_px - entry_px) * qty * sign
            denom = entry_px * qty
            fields["exit_price"] = exit_px
            fields["pnl"] = round(pnl, 2)
            fields["pnl_pct"] = (pnl / denom) if denom else 0.0
            # P.98 B2 — exit slippage ONLY when the exit price is the close
            # order's REAL fill: a quote-mid mark measured against a quote
            # mid would read 0 by construction, which is not a measurement.
            if close_fill_px is not None:
                exit_slip_bps = self._adverse_bps(
                    "SELL" if sign > 0 else "BUY", close_ref, close_fill_px
                )
                if exit_slip_bps is not None:
                    fields["exit_slippage_bps"] = exit_slip_bps
                    fields["realized_slippage_bps_round_trip"] = (
                        self._round_trip_bps(
                            getattr(trade, "slippage_bps", None), exit_slip_bps
                        )
                    )
        else:
            log.warning(
                "paper.close_no_exit_price",
                trade_id=trade_id,
                symbol=trade.symbol,
            )

        # P.57 — if the persist fails, do NOT purge the in-memory index:
        # the row is still OPEN, so keep its order ids registered for a
        # retry / a later fill instead of orphaning it.
        try:
            # P.102 — conditional: a stream-delivered stop/target fill can
            # close the row while this close was at the broker.
            closed_now = await close_trade_if_open(self.trades, trade_id, **fields)
        except Exception as e:
            log.warning("paper.close_persist_err", trade_id=trade_id, err=str(e))
            return False
        if not closed_now:
            log.info("paper.close_row_already_closed", trade_id=trade_id)
            self._forget_trade(trade_id)
            return True
        if self.broadcaster is not None and exit_px is not None:
            self.broadcaster.publish(
                "TRADES",
                {
                    "id": trade_id,
                    "symbol": trade.symbol,
                    "exit_price": exit_px,
                    "pnl": fields.get("pnl"),
                    "reason": reason,
                    "status": "CLOSED",
                    "event": "CLOSE",
                },
            )
        self._forget_trade(trade_id)
        await self._notify_close(trade_id)
        return True
