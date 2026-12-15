"""Reconciler — periodic diff between Alpaca state and the DB.

Runs every `interval_seconds` during RTH. Idempotent on `alpaca_order_id`
UNIQUE: if a row already exists with that ID we skip insert. The DB column
is a UNIQUE INDEX, so the database catches drift even if our snapshot is
stale.

Failure modes the reconciler covers:

  1. We submit a trade and crash before persisting → reconciler ingests the
     orphan order from Alpaca and creates a `RECONCILED_FROM_ALPACA` row.
     (P.80 — this also surfaces OTHER installs' fills on the shared paper
     account as visible external activity.)
  2. A user closes a position from the Alpaca UI → reconciler sees DB=OPEN
     but Alpaca has no position; closes the DB row with reason
     `RECONCILED_EXTERNAL`.
  3. P.80 — BROKER-TRUTH FILL SYNC. The trade-updates stream delivered
     NOTHING, so entry fills were never processed (rows wedge at
     sm_state=PENDING_FILL) and bracket-leg exits never closed. (P.80
     blamed a one-consumer limit on the shared paper account; P.102 found
     the stream had simply never connected — `_supervise` handed a coroutine
     to a thread. The stream now runs; this sync stays the backstop for
     reconnect gaps, fills that land before the order index is written, and
     restarts.) The reconciler reads the ORDER record itself:
     a filled entry finalizes the row (real entry price, sm_state=ENTERED)
     and a filled bracket child leg closes it with the REAL exit fill
     (pnl + TARGET/STOP). A row is marked NEVER_FILLED **only** on broker
     evidence (terminal status + zero fill) — never on sm_state alone.
     Before P.80, the sm_state-only stamp ERASED five genuinely-filled
     round-trips (net +$525.27) over July 15-17 2026.

Per plan §11.2 risk #1, the reconciler must NOT compete with the trading
loop on writes — both go through WriteQueue.
"""
from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import Any

import structlog

from app.db.repos.trades_repo import TradesRepo, close_trade_if_open
from app.modules.market_data.alpaca_client import AlpacaClient

log = structlog.get_logger("executor.reconciler")


def _naive(dt: Any) -> datetime | None:
    """Normalize an (aware or naive) datetime to naive for comparison;
    None / non-datetimes return None."""
    if not isinstance(dt, datetime):
        return None
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


INGEST_WATERMARK_KEY = "reconciler_ingest_watermark"
# P.107 — the broker ACCOUNT the reconciler last ran against.
ACCOUNT_FP_KEY = "reconciler_account_fingerprint"


def adverse_slippage_bps(
    side: Any, reference: Any, fill_px: Any
) -> float | None:
    """P.82 / P.98 B2 — signed slippage of ONE fill against its reference
    price, ADVERSE-POSITIVE: a BUY filling ABOVE the reference (paid up)
    or a SELL filling BELOW it (received less) is positive; a favorable
    fill is negative. `side` is the side of the FILL itself (for an exit
    leg that is the opposite of the trade's entry side).

    Returns None — never 0 — when either price is unusable (missing,
    non-numeric, or <= 0): a zero reference is a data bug upstream, not a
    100% slippage event, and an unknown measurement must stay NULL.
    Shared by the reconciler's entry/exit recovery and PaperExecutor's
    handle_fill / close so every persisted bps carries one convention.
    """
    try:
        ref = float(reference) if reference is not None else 0.0
        px = float(fill_px) if fill_px is not None else 0.0
    except (TypeError, ValueError):
        return None
    if ref <= 0 or px <= 0:
        return None
    bps = (px - ref) / ref * 10_000.0
    if str(side or "").upper() == "SELL":
        bps = -bps
    return round(bps, 3)


def round_trip_slippage_bps(entry_bps: Any, exit_bps: Any) -> float | None:
    """P.98 B2 — entry + exit bps when BOTH legs are known, else None
    (a half-measured round trip is not a round-trip number)."""
    if entry_bps is None or exit_bps is None:
        return None
    try:
        return round(float(entry_bps) + float(exit_bps), 3)
    except (TypeError, ValueError):
        return None


def _origin_label(client_order_id: Any, *, own_account: bool = False) -> str:
    """P.89 — which SYSTEM placed an order on the shared paper account.

    p48.2+ installs stamp `tra-<instance8>-<hex>` client_order_ids;
    older builds stamped a generic `bot-`/`spread-` prefix (a TRA
    install, but unidentifiable); anything else is manual / non-TRA.
    """
    coid = str(client_order_id or "")
    if coid.startswith("tra-") and len(coid) >= 12:
        return f"TRA-{coid[4:12]}"
    if coid.startswith(("bot-", "spread-")):
        return "TRA install (unlabeled, pre-p48.2)"
    # P.91 Batch 5 - on the operator's OWN account there is no "other
    # install": an unstamped order is the operator trading by hand (or
    # another app on their key), and saying so is more useful than the
    # shared-account phrasing.
    return "manual / other app" if own_account else "non-TRA / manual"


class Reconciler:
    #: Broker order statuses that mean "this order will never fill".
    TERMINAL_NO_FILL = frozenset({"canceled", "cancelled", "rejected", "expired"})

    def __init__(
        self,
        *,
        alpaca: AlpacaClient,
        trades: TradesRepo,
        broadcaster=None,
        interval_seconds: float = 30.0,
        audit_logger=None,
        slippage_repo=None,
        engine_state_repo=None,
        mode: str | None = None,
        own_account: bool = False,
        heartbeat_repo=None,
    ):
        # P.101 review 19 — the reconciler had no liveness signal: a pass
        # that failed every cycle, or a loop that died, showed nowhere on
        # TASKS. Bumped once per pass (with the pass's error, if any).
        self.heartbeat_repo = heartbeat_repo
        #: P.101 review 19 — when the last pass read the broker cleanly
        #: (naive UTC), and the last pass's broker-read error (None when it
        #: read cleanly). The incident sweep closes RECONCILER_DEGRADED once
        #: a clean pass follows it, across a restart.
        self.last_pass_ok_at: datetime | None = None
        self.last_pass_error: str | None = None
        self.alpaca = alpaca
        self.trades = trades
        # P.91 Batch 4 review R6 — the runtime mode, normalized exactly like
        # PaperExecutor does. Used to tag an ADOPTED own fill with the book
        # it actually belongs to. Before this the adopt branch hardcoded
        # "PAPER", so in LIVE a real-money position recovered by the
        # reconciler was written as a PAPER row and became permanently
        # invisible to BOTH source-scoped LIVE gates (the concurrent-position
        # cap and the PDT day-trade count), while inflating the PAPER book.
        self.mode = (mode or "").upper() or None
        # P.91 Batch 5 - True when the broker account belongs to THIS
        # operator alone (their own key), False for the shared built-in
        # paper account. On an own account the pre-existing manual order
        # history is the operator's OWN trading, not another install --
        # ingesting all of it as RECONCILED rows on first connect would
        # flood the trade log with hundreds of rows the bot never placed.
        # The watermark below bounds ingestion to activity from the moment
        # this install first saw the account.
        self.own_account = bool(own_account)
        self._ingest_since: datetime | None = None
        self._watermark_loaded = False
        # P.107 — the ACCOUNT this reconciler is talking to, as
        # {venue, key_last4}. run_once() scoped the open book by MODE only
        # (P.103 G1), never by ACCOUNT: after a key swap the broker is a
        # DIFFERENT Alpaca account, the old positions are absent from it,
        # and branch (e) booked them CLOSED at a quote-mid price no fill
        # ever produced — while the real positions stayed open, and
        # unmanageable, on the previous account. `None` until the first
        # pass resolves it.
        self._account_fp: str | None = None
        self._account_changed_at: datetime | None = None
        self.broadcaster = broadcaster
        # P.90 review — liquidation order ids (close_position /
        # close_all_positions fills) were MEMORY-ONLY on the AlpacaClient:
        # after any restart the set was empty, so the B3 own-order filter
        # rejected this install's OWN kill-switch/max-hold close fills and
        # the orphan-close path booked a next-morning quote mid instead of
        # the real fill (wrong realized pnl feeding equity + the breaker).
        # The reconciler persists the union to engine_state each pass and
        # rehydrates it here, so own closes stay provable across restarts.
        self.engine_state_repo = engine_state_repo
        self._persisted_liq_ids: set[str] = set()
        #: Insertion-ordered mirror of the set above — the trim keeps the
        #: MOST RECENT 500, which a set cannot express.
        self._liq_id_order: list[str] = []
        self._liq_ids_loaded = False
        # P.101 review 9 — failed reads of the saved ids so far (they are
        # read until the first success, so these are failures in a row),
        # and the ET day RECONCILER_LIQ_IDS_UNREADABLE was last audited.
        self._liq_unread_streak = 0
        self._liq_unread_audit_day: str | None = None
        # P.80 — reconciler book mutations were previously INVISIBLE in
        # LIVE DECISIONS (broadcaster-only, no audit rows); every action
        # now lands in the hash-chained audit log when a logger is wired.
        self.audit_logger = audit_logger
        # P.82 — with no trade-updates stream (it never connected before
        # P.102), this REST sync was the bot's only chance to observe its
        # own realized entry slippage (intended price vs broker fill), and it
        # still measures every entry fill it recovers.
        self.slippage_repo = slippage_repo
        self.interval = interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        # P.80 — rate-limit the "order not in the list_orders window" warn
        # to once per trade id (a stale PENDING row would otherwise warn
        # every 30s forever).
        self._warned_missing_order: set[int] = set()
        # P.90 B4 — async callback invoked with the CLOSED trade row after
        # a reconciler close persists; lifespan wires it to
        # orchestrator.fanout_close (strategy on_close + adaptive learner).
        self.on_close = None
        # P.100 verification V04 — async callback
        # (order_id, fill_price, filled_qty, terminal) invoked when this pass
        # recovers an ENTRY fill the stream never delivered. Lifespan wires
        # it to the executor's LIVE risk true-up; without it the C7 true-up
        # could never run in production (before P.102 the stream never
        # connected) and the daily risk budget stayed at worst-case all day.
        self.on_entry_fill = None
        # P.101 review 6 — `(trade_id) -> bool`, True while the executor (or
        # the kill switch, through the same claim) is closing that trade. A
        # pass that closed such a row from the position alone booked the
        # residual close's price for the whole row (a leg had sold part of
        # it) and fanned the close out before close() could book the
        # blended price. Lifespan wires it to `executor.close_in_flight`.
        self.close_in_flight = None

    async def _notify_entry_fill(
        self, order_id: str, fill_price: float, filled_qty: int, terminal: bool
    ) -> None:
        cb = self.on_entry_fill
        if cb is None or not order_id:
            return
        try:
            await cb(order_id, fill_price, filled_qty, terminal)
        except Exception as e:
            log.warning(
                "reconciler.on_entry_fill_cb_err", order_id=order_id, err=str(e)
            )

    def _close_running(self, trade: Any) -> bool:
        fn = self.close_in_flight
        if fn is None:
            return False
        try:
            return bool(fn(getattr(trade, "id", None)))
        except Exception:  # noqa: BLE001 — never blocks the pass
            return False

    async def _notify_close(self, trade_id: int) -> None:
        """P.90 B4 — fan a reconciler-closed trade out to the orchestrator.
        Best-effort; never breaks the tick."""
        cb = self.on_close
        if cb is None:
            return
        try:
            row = await self.trades.get(trade_id)
            if row is not None:
                await cb(row)
        except Exception as e:
            log.warning(
                "reconciler.on_close_cb_err", trade_id=trade_id, err=str(e)
            )

    async def _audit(self, action: str, payload: dict[str, Any]) -> None:
        """Best-effort audit emission — a logging failure must never break
        a reconciliation tick (mirrors the baseline runner's posture)."""
        if self.audit_logger is None:
            return
        try:
            await self.audit_logger.record(
                action=action, user="reconciler", payload=payload
            )
        except Exception as e:  # pragma: no cover — defensive
            log.warning("reconciler.audit_emit_failed", action=action, err=str(e))

    async def _record_entry_slippage(
        self, t, *, intended_px: float, fill_px: float, order
    ) -> float | None:
        """P.82 — best-effort realized-slippage observation on a recovered
        entry fill. Signed adverse-positive: a BUY filling ABOVE the
        intended price (or a SELL filling below) is positive bps. Never
        breaks the tick; skipped when the intended price is unusable (a
        zero intended price is a data bug upstream, not a 100% slippage
        event).

        P.98 B2 — ALSO persists the measurement as `trades.slippage_bps`
        on the row (previously NULL on every real row: handle_fill's writer
        needed a signal_price no fanout passes, and this path wrote only
        slippage_log). The row write is independent of the log repo being
        wired; each write is best-effort on its own. Returns the bps so the
        same pass can fold it into a round-trip figure when the exit leg
        also recovers, or None when nothing was measured."""
        bps = adverse_slippage_bps(t.side, intended_px, fill_px)
        if bps is None:
            return None
        try:
            await self.trades.update_fields(t.id, slippage_bps=bps)
        except Exception as e:  # pragma: no cover — defensive
            log.warning(
                "reconciler.slippage_row_write_failed", trade_id=t.id, err=str(e)
            )
        if self.slippage_repo is not None:
            try:
                await self.slippage_repo.insert(
                    symbol=t.symbol,
                    signal_price=intended_px,
                    fill_price=fill_px,
                    slippage_bps=bps,
                    trade_id=t.id,
                    ts=self._naive_utc(getattr(order, "filled_at", None)),
                )
            except Exception as e:  # pragma: no cover — defensive
                log.warning(
                    "reconciler.slippage_record_failed", trade_id=t.id, err=str(e)
                )
        return bps

    @staticmethod
    def _bracket_exit_reference(t, reason: str) -> float | None:
        """P.98 B2 — the honest reference for a bracket child-leg exit:
        the row's own stop_price for the STOP leg, target_price for the
        TARGET leg. A CLOSE (max-hold / manual / external) has no bracket
        reference → None (the executor's close path measures those against
        the pre-close quote mid; the reconciler leaves them NULL)."""
        if reason == "STOP":
            return getattr(t, "stop_price", None)
        if reason == "TARGET":
            return getattr(t, "target_price", None)
        return None

    @staticmethod
    def _naive_utc(dt: datetime | None) -> datetime:
        """Normalize a (possibly tz-aware) broker timestamp to the codebase's
        naive-UTC storage convention; None falls back to now."""
        if dt is None:
            return datetime.now(UTC).replace(tzinfo=None)
        if dt.tzinfo is not None:
            return dt.astimezone(UTC).replace(tzinfo=None)
        return dt

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        # P.101 review 19 — named, so the wiring check and a task dump can
        # find it.
        self._task = asyncio.create_task(self._run(), name="reconciler")
        # P.45.C2 — supervise the loop task. `_run()` wraps each tick,
        # but an error in the wait/sleep path could still end the task
        # silently; this surfaces that instead of the reconciler just
        # vanishing.
        self._task.add_done_callback(self._on_task_done)
        # P.101 review 19 — this process runs the reconciler now (the row
        # is watched for death from here on).
        if self.heartbeat_repo is not None:
            with contextlib.suppress(Exception):
                self.heartbeat_repo.note_spawned("reconciler")
        log.info("reconciler.started", interval_s=self.interval)

    @staticmethod
    def _on_task_done(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.error("reconciler.task_died", exc_info=exc)

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        # P.101 review 19 — stopped on purpose: not a dead loop.
        if self.heartbeat_repo is not None:
            with contextlib.suppress(Exception):
                self.heartbeat_repo.note_stopped("reconciler")
        # P.101 review 9 — last save of this process's own close ids. The
        # broker client keeps them in memory only and a soft_restart builds
        # a new client, so ids no pass could save (the saved list stayed
        # unread, or the last write failed) were lost. Bounded; never fails
        # stop().
        try:
            await asyncio.wait_for(
                self._flush_liq_ids(), timeout=self.FINAL_FLUSH_TIMEOUT_S
            )
        except Exception as e:  # noqa: BLE001
            log.warning(
                "reconciler.liq_ids_final_flush_err",
                err=str(e) or type(e).__name__,
            )
        log.info("reconciler.stopped")

    async def _run(self) -> None:
        while not self._stop.is_set():
            _err: str | None = None
            try:
                await self.run_once()
                _err = self.last_pass_error
            except Exception as e:
                log.exception("reconciler.tick_err", err=str(e))
                _err = (str(e) or type(e).__name__)[:200]
            # P.101 review 19 — liveness, with this pass's error. The
            # registered interval covers a bounded worst-case pass (each
            # broker read is bounded, but a 504 storm can hold one for ~90 s)
            # so a slow pass does not read as a dead reconciler.
            if self.heartbeat_repo is not None:
                with contextlib.suppress(Exception):
                    await self.heartbeat_repo.bump(
                        "reconciler",
                        expected_interval_s=int(
                            max(120.0, float(self.interval))
                        ),
                        last_error=_err,
                    )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)

    @staticmethod
    def _iter_orders_with_legs(alpaca_orders):
        """P.79 R6 — yield each top-level order AND its nested bracket child
        legs. `list_orders(nested=True)` hangs the stop_loss/take_profit child
        legs off the parent's `.legs`, and the REAL close fill for a bracketed
        trade lives on a NESTED leg (its own child order id). Resolving the
        exit price from top-level orders only missed it → the reconciler booked
        a quote-mid ESTIMATE instead of the true fill (wrong pnl → feeds the
        breaker + equity) and mislabelled a real TARGET/STOP as RECONCILED."""
        for o in alpaca_orders:
            yield o
            for leg in (getattr(o, "legs", None) or []):
                yield leg

    @classmethod
    def _resolve_exit_price(
        cls, trade, alpaca_orders, *, own_ids: set[str] | None = None
    ) -> float | None:
        """P.56 — the fill price of the close leg for an orphan trade:
        the most-recent filled order (or nested bracket leg — P.79 R6) on
        the same symbol whose side is OPPOSITE the entry.

        P.90 B3 — OWN-ORDER filter. On the SHARED paper account the
        most-recent opposite-side fill on a symbol can belong to ANOTHER
        install; booking it as OUR exit fabricates realized pnl. A
        top-level order (and its nested legs) is considered only when it
        is provably ours: it IS the trade's own parent order, its
        client_order_id carries this install's `tra-<instance8>-` stamp,
        or its id is in `own_ids` (this process's recorded liquidation
        orders). Unprovable orders are skipped — the freshness-gated
        quote-mid fallback is more honest than a foreign fill.
        """
        close_side = "sell" if (trade.side or "").upper() == "BUY" else "buy"
        prefix = None
        try:
            from app.modules.market_data.alpaca_client import _instance_tag

            tag = _instance_tag()
            prefix = f"tra-{tag}-" if tag else None
        except Exception:
            prefix = None
        own_ids = own_ids or set()
        parent_id = str(getattr(trade, "alpaca_order_id", "") or "")
        best = None
        best_ts = None
        for o in alpaca_orders:
            oid = str(getattr(o, "id", "") or "")
            coid = str(getattr(o, "client_order_id", "") or "")
            ours = (
                (bool(parent_id) and oid == parent_id)
                or (prefix is not None and coid.startswith(prefix))
                or (oid in own_ids)
            )
            if not ours:
                continue
            for cand in (o, *(getattr(o, "legs", None) or [])):
                sym = str(getattr(cand, "symbol", "")).upper()
                if sym != (trade.symbol or "").upper():
                    continue
                if str(getattr(cand, "side", "")).lower() != close_side:
                    continue
                fap = getattr(cand, "filled_avg_price", None)
                if fap is None or float(fap) <= 0:
                    continue
                ts = getattr(cand, "filled_at", None) or getattr(
                    cand, "submitted_at", None
                )
                # P.57 — pick the genuinely most-recent close fill. The
                # prior `or best_ts is None` tail overwrote `best` with
                # the LAST matching order whenever the first match had
                # ts=None, so an orphan close could record the wrong
                # exit price.
                if best is None or (
                    ts is not None and (best_ts is None or ts > best_ts)
                ):
                    best = float(fap)
                    best_ts = ts
        return best

    @staticmethod
    def _filled_exit_leg(own, *, entry_px: float, is_buy: bool) -> tuple[Any, str] | None:
        """P.80 — find the FULLY-FILLED bracket child leg on the trade's own
        parent order and classify it TARGET (limit leg) vs STOP (stop leg).

        Returns ``(leg, reason)`` or None. A partially-filled leg returns
        None (the row stays OPEN; the P.57 partial-fill posture — the
        external-close path finishes it once the position is flat). Leg type
        comes from the normalized ``order_type`` when present, else falls
        back to price-vs-entry inference (target is the profitable side).
        """
        for leg in (getattr(own, "legs", None) or []):
            if str(getattr(leg, "status", "")).lower() != "filled":
                continue
            fap = getattr(leg, "filled_avg_price", None)
            if fap is None or float(fap) <= 0:
                continue
            otype = str(getattr(leg, "order_type", "") or "").lower()
            if otype.startswith("stop"):
                reason = "STOP"
            elif otype == "limit":
                reason = "TARGET"
            elif entry_px > 0:
                won = (float(fap) >= entry_px) if is_buy else (float(fap) <= entry_px)
                reason = "TARGET" if won else "STOP"
            else:
                reason = "CLOSE"
            return leg, reason
        return None

    async def _note_broker_read_failure(self, e: Exception) -> None:
        """P.90 B9 — a PERSISTENTLY failing reconciler means fills are
        not being synced (the P.80 lesson: the book silently rots).
        After 10 consecutive failed passes (~5 min at the 30s cadence)
        emit RECONCILER_DEGRADED once per episode — it is in the
        critical set, so the badge goes red + alerts fan out. Shared by
        BOTH broker reads (orders + positions): either one failing
        aborts the pass before any fill sync."""
        self._list_err_streak = getattr(self, "_list_err_streak", 0) + 1
        if (
            self._list_err_streak >= 10
            and not getattr(self, "_degraded_audited", False)
        ):
            self._degraded_audited = True
            if self.audit_logger is not None:
                try:
                    await self.audit_logger.record(
                        action="RECONCILER_DEGRADED",
                        user="system",
                        payload={
                            "consecutive_errors": self._list_err_streak,
                            "last_error": str(e)[:200],
                        },
                    )
                except Exception:
                    pass

    #: P.101 review 9 — failed reads in a row of the saved liquidation ids
    #: after which Direction 2 stops waiting for them (a position that went
    #: flat is booked from a quote again, so a realized loss is not kept out
    #: of the daily-loss breaker for long) and the condition is audited,
    #: once per ET day. About 1.5 min at the 30 s cadence.
    LIQ_IDS_UNREAD_PASSES = 3
    #: P.101 review 9 — bound on stop()'s final save of the ids.
    FINAL_FLUSH_TIMEOUT_S = 5.0

    def _live_liq_ids(self) -> set[str]:
        """The broker client's in-memory liquidation ids. Never raises."""
        try:
            return {
                str(x)
                for x in (
                    getattr(self.alpaca, "liquidation_order_ids", None) or ()
                )
                if x
            }
        except Exception:  # noqa: BLE001
            return set()

    async def _note_liq_ids_unread(self, e: Exception) -> None:
        """P.101 review 9 — count a failed read of the saved liquidation
        ids. From the LIQ_IDS_UNREAD_PASSES-th failure in a row, audit
        RECONCILER_LIQ_IDS_UNREADABLE once per ET day. Until a read
        succeeds, this process's own close ids are not saved (a restart
        loses them), external fills are not ingested, and a position that
        went flat is booked from a quote estimate. The only signal used to
        be a per-pass log warning. Never raises."""
        self._liq_unread_streak = getattr(self, "_liq_unread_streak", 0) + 1
        if self._liq_unread_streak < self.LIQ_IDS_UNREAD_PASSES:
            return
        try:
            from zoneinfo import ZoneInfo

            day = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
        except Exception:  # noqa: BLE001
            day = datetime.now(UTC).date().isoformat()
        if getattr(self, "_liq_unread_audit_day", None) == day:
            return
        self._liq_unread_audit_day = day
        unsaved = sorted(self._live_liq_ids() - self._persisted_liq_ids)
        log.error(
            "reconciler.liq_ids_unreadable",
            failed_reads=self._liq_unread_streak,
            unsaved_close_ids=len(unsaved),
            err=str(e)[:200],
        )
        await self._audit(
            "RECONCILER_LIQ_IDS_UNREADABLE",
            {
                "failed_reads": self._liq_unread_streak,
                "last_error": str(e)[:200],
                "unsaved_close_ids": unsaved[:50],
                "note": (
                    "the saved liquidation order ids cannot be read: this "
                    "process's own close ids are not being saved (a "
                    "restart before a read succeeds loses them), external "
                    "fills are not ingested, and positions that went flat "
                    "are booked from a quote estimate"
                ),
            },
        )

    async def _flush_liq_ids(self) -> None:
        """P.101 review 9 — stop()'s last save of this process's own close
        ids that no pass saved. Re-reads the saved list and only appends to
        it, so an unread or stale list is never written over. On failure
        the ids are logged: after a restart they will not be recognised as
        this install's closes."""
        if self.engine_state_repo is None:
            return
        pending = self._live_liq_ids() - self._persisted_liq_ids
        if not pending:
            return
        try:
            stored = await self.engine_state_repo.get(
                "reconciler_liquidation_order_ids"
            )
            order = (
                [str(x) for x in stored if x] if isinstance(stored, list) else []
            )
            add = sorted(pending - set(order))
            if add:
                order = (order + add)[-500:]
                await self.engine_state_repo.set(
                    "reconciler_liquidation_order_ids", list(order)
                )
        except Exception as e:  # noqa: BLE001
            log.error(
                "reconciler.liq_ids_unsaved_at_stop",
                count=len(pending),
                ids=sorted(pending)[:50],
                err=str(e)[:200],
            )
            return
        self._liq_id_order = order
        self._persisted_liq_ids = set(order)
        self._liq_ids_loaded = True
        log.info("reconciler.liq_ids_saved_at_stop", count=len(add))

    async def _ensure_ingest_watermark(self) -> None:
        """P.91 Batch 5 - resolve the external-fill ingest floor ONCE.

        Loaded lazily inside the tick (never in `start()`) so a slow or
        failing DB read can't stop the reconciler from running -- the same
        shape the P.90 liquidation-id set already uses.

        Persisted as {venue, key_last4, since}. A change of venue or key
        means a DIFFERENT account, so the watermark resets to now: the new
        account's pre-existing history is not this install's to adopt.
        Fails OPEN (no watermark = pre-P.91 behaviour) so a storage problem
        can never silently drop real reconciliation.
        """
        if self._watermark_loaded:
            return
        self._watermark_loaded = True
        if not self.own_account or self.engine_state_repo is None:
            return
        venue = str(getattr(self.alpaca, "venue", "") or self.mode or "")
        try:
            _k = str(getattr(self.alpaca, "_api_key", "") or "")
        except Exception:  # noqa: BLE001
            _k = ""
        key_last4 = _k[-4:] if _k else ""
        now = datetime.now(UTC).replace(tzinfo=None)
        try:
            raw = await self.engine_state_repo.get(INGEST_WATERMARK_KEY)
        except Exception as e:  # noqa: BLE001 - fail OPEN
            log.warning("reconciler.watermark_read_err", err=str(e))
            return
        if (
            isinstance(raw, dict)
            and str(raw.get("venue") or "") == venue
            and str(raw.get("key_last4") or "") == key_last4
        ):
            since = raw.get("since")
            if isinstance(since, str):
                try:
                    self._ingest_since = self._naive_utc(
                        datetime.fromisoformat(since)
                    )
                    return
                except Exception:  # noqa: BLE001 - corrupt value -> re-stamp
                    pass
        # First connect to THIS account (or the key/venue changed): start
        # the clock now.
        self._ingest_since = now
        try:
            await self.engine_state_repo.set(
                INGEST_WATERMARK_KEY,
                {
                    "venue": venue,
                    "key_last4": key_last4,
                    "since": now.isoformat(),
                },
            )
            log.info(
                "reconciler.ingest_watermark_set",
                venue=venue,
                since=now.isoformat(),
                note=(
                    "own account -- pre-existing external history is NOT "
                    "ingested"
                ),
            )
        except Exception as e:  # noqa: BLE001
            log.warning("reconciler.watermark_write_err", err=str(e))

    def _account_fingerprint(self) -> str:
        """`venue:key_last4` for the broker client in use. Same inputs the
        ingest watermark already fingerprints with (P.91 Batch 5) — lifted
        out so it is computed on EVERY pass, and for every account, not
        only when `own_account` is true."""
        venue = str(getattr(self.alpaca, "venue", "") or self.mode or "")
        try:
            k = str(getattr(self.alpaca, "_api_key", "") or "")
        except Exception:  # noqa: BLE001
            k = ""
        return f"{venue}:{k[-4:] if k else ''}"

    async def _detect_account_change(self) -> bool:
        """True on the FIRST pass after the broker account changed.

        P.107 — the operator swaps the shared built-in paper key for their
        own. Everything downstream still believes the open rows belong to
        the account it can see, so a row whose symbol is absent is read as
        "closed externally" and priced from a quote. It was not closed: it
        is still open on an account this install can no longer reach.
        Fails CLOSED (returns False) on any storage problem — an
        unnecessary orphan-close is the pre-P.107 behaviour, whereas a
        spurious "account changed" would strand live rows.
        """
        fp = self._account_fingerprint()
        prev = self._account_fp
        self._account_fp = fp
        if prev is None:
            # First pass of this process: fall back to the persisted value
            # so a restart across a key swap still detects it.
            if self.engine_state_repo is None:
                return False
            try:
                raw = await self.engine_state_repo.get(ACCOUNT_FP_KEY)
            except Exception as e:  # noqa: BLE001 — fail closed
                log.warning("reconciler.account_fp_read_err", err=str(e)[:200])
                return False
            stored = str(raw.get("fp") or "") if isinstance(raw, dict) else ""
            changed = bool(stored) and stored != fp
        else:
            changed = prev != fp
        if changed:
            self._account_changed_at = datetime.now(UTC).replace(tzinfo=None)
            log.warning(
                "reconciler.account_changed",
                previous=prev,
                current=fp,
                note=(
                    "open rows from the previous account are NOT closed and "
                    "NOT priced -- they remain open there"
                ),
            )
        if self.engine_state_repo is not None and (changed or prev is None):
            with contextlib.suppress(Exception):
                await self.engine_state_repo.set(ACCOUNT_FP_KEY, {"fp": fp})
        return changed

    def _skip_pre_watermark(self, order: Any, coid: str, our_prefix) -> bool:
        """True when an EXTERNAL fill predates this install's first sight of
        the operator's own account. Orders THIS install stamped are always
        ingested regardless of age (and when the instance tag is
        unavailable, any TRA-stamped id is treated as ours -- fail toward
        ingesting rather than dropping a real bot fill)."""
        if self._ingest_since is None:
            return False
        c = str(coid or "")
        if our_prefix is not None:
            if c.startswith(our_prefix):
                return False
        elif c.startswith(("tra-", "bot-", "spread-")):
            return False
        filled = self._naive_utc(getattr(order, "filled_at", None))
        if filled is None:
            return False
        return filled < self._ingest_since

    # P.98 (review) — per-pass bound on individual order fetches, and how
    # long a fetched order is reused before it is fetched again.
    MAX_OUT_OF_WINDOW_FETCHES = 20
    OUT_OF_WINDOW_CACHE_S = 60.0

    async def _fetch_out_of_window_orders(
        self, open_trades, orders_by_id: dict, alpaca_orders: list
    ) -> None:
        """Fetch, one by one, the OWN order of every OPEN row the list window
        did not return, so the fill-authority paths still see real broker
        evidence for a position older than the window (or pushed off a busy
        shared account's newest-500 page).

        Only this install's own rows are fetched (their order ids come from
        the book). Results are merged into ``orders_by_id`` and into the list
        the exit-price resolver scans. Fetching stops at the first broker
        error so a flaky REST path is not hammered. Never raises; a broker
        without ``get_order`` (DEMO, test doubles) makes this a no-op.
        """
        get_order = getattr(self.alpaca, "get_order", None)
        if get_order is None:
            return
        import time as _time

        cache = getattr(self, "_oow_cache", None)
        if cache is None:
            cache = {}
            self._oow_cache = cache
        now = _time.monotonic()
        fetched = 0
        skipped = 0
        for t in open_trades or []:
            oid = str(getattr(t, "alpaca_order_id", "") or "")
            if not oid or oid in orders_by_id:
                continue
            hit = cache.get(oid)
            if hit is not None and now - hit[0] < self.OUT_OF_WINDOW_CACHE_S:
                ref = hit[1]
            else:
                if fetched >= self.MAX_OUT_OF_WINDOW_FETCHES:
                    skipped += 1
                    continue
                fetched += 1
                try:
                    try:
                        ref = await get_order(oid, nested=True)
                    except TypeError:
                        ref = await get_order(oid)
                except Exception as e:  # noqa: BLE001
                    log.warning(
                        "reconciler.out_of_window_fetch_err",
                        trade_id=getattr(t, "id", None),
                        order_id=oid,
                        err=str(e),
                    )
                    break
                cache[oid] = (now, ref)
            if ref is None:
                continue
            orders_by_id[oid] = ref
            alpaca_orders.append(ref)
        if skipped:
            log.warning(
                "reconciler.out_of_window_fetch_capped",
                skipped=skipped,
                cap=self.MAX_OUT_OF_WINDOW_FETCHES,
            )
        live = {
            str(getattr(t, "alpaca_order_id", "") or "") for t in open_trades or []
        }
        for k in [k for k in cache if k not in live]:
            cache.pop(k, None)

    async def run_once(self) -> dict[str, int]:
        """Single reconciliation pass. Returns counts for telemetry."""
        # P.102 — taken BEFORE the broker reads: Direction 3 treats any row
        # written after this as newer than its position snapshot.
        pass_started = datetime.now(UTC).replace(tzinfo=None)
        await self._ensure_ingest_watermark()
        # Pull broker state. P.90 C6 — on the SHARED paper account other
        # installs' churn can push our own orders out of a thin window
        # (200 was ~a busy morning), leaving our fills "unverifiable" and
        # rows stuck OPEN. Bound by TIME with a deeper limit.
        #
        # P.98 (review) — the window used to be 7 days, "comfortably past the
        # 5-trading-day platform hold cap". P.98 C raised that cap to 35 days
        # for MULTI_DAY plans, so from day 8 of a QUALITY (21 d) or
        # CROSS_ASSET (35 d) hold the parent order and its bracket legs fell
        # out of this read: a stop fill was booked from a quote mid as
        # RECONCILED_EXTERNAL and a phantom-closed position could never be
        # re-adopted. The window now spans the longest hold the platform can
        # apply plus a margin, and any OPEN row whose own order is still
        # missing is fetched individually (_fetch_out_of_window_orders).
        try:
            from datetime import timedelta as _td

            from app.modules.risk.config import MAX_HOLD_CAP_MULTI_DAY_SECONDS

            _window_days = int(MAX_HOLD_CAP_MULTI_DAY_SECONDS // 86_400) + 2
            # True only when the broker honoured the time bound; Direction 1
            # uses it to keep each path's historical ingest scope exactly.
            _bounded_read = False
            try:
                alpaca_orders = await self.alpaca.list_orders(
                    status="all",
                    limit=500,
                    after=datetime.now(UTC) - _td(days=_window_days),
                )
                _bounded_read = True
            except TypeError:
                # Test doubles / brokers that predate the `after` kwarg.
                # Nested so a failure of THIS retry still lands in the
                # outer error branch instead of escaping run_once.
                alpaca_orders = await self.alpaca.list_orders(
                    status="all", limit=500
                )
        except Exception as e:
            log.warning("reconciler.list_orders_err", err=str(e))
            # P.101 review 19 — this branch left last_pass_error unset, so
            # the heartbeat of a pass that could not read orders cleared its
            # error and read healthy.
            self.last_pass_error = (str(e) or type(e).__name__)[:200]
            await self._note_broker_read_failure(e)
            return {
                "inserted": 0,
                "entry_fills": 0,
                "exits_closed": 0,
                "external_closed": 0,
                "canceled": 0,
                "errors": 1,
            }
        try:
            alpaca_positions = await self.alpaca.list_positions()
        except Exception as e:
            log.warning("reconciler.list_positions_err", err=str(e))
            # P.90 review — this branch used to return WITHOUT touching
            # the error streak, so a reconciler that persistently failed
            # at list_positions (orders read fine each tick) aborted
            # every pass before any fill sync yet NEVER reached the
            # 10-failure RECONCILER_DEGRADED threshold — the exact
            # "book silently rots with a green badge" condition B9 was
            # built to alert on. Both broker reads now feed one streak.
            self.last_pass_error = (str(e) or type(e).__name__)[:200]
            await self._note_broker_read_failure(e)
            return {
                "inserted": 0,
                "entry_fills": 0,
                "exits_closed": 0,
                "external_closed": 0,
                "canceled": 0,
                "errors": 1,
            }

        # P.90 B9 — broker reads succeeded: close any degraded episode.
        # P.101 review 19 — and say so in the audit log (paired with the
        # degraded action, so its incident closes; it only logged before,
        # and the incident stayed open forever).
        self.last_pass_ok_at = datetime.now(UTC).replace(tzinfo=None)
        self.last_pass_error = None
        if getattr(self, "_list_err_streak", 0):
            if getattr(self, "_degraded_audited", False):
                log.info(
                    "reconciler.recovered",
                    after_errors=self._list_err_streak,
                )
                if self.audit_logger is not None:
                    with contextlib.suppress(Exception):
                        await self.audit_logger.record(
                            action="RECONCILER_RECOVERED",
                            user="system",
                            payload={"after_errors": self._list_err_streak},
                        )
            self._list_err_streak = 0
            self._degraded_audited = False

        alpaca_position_symbols = {p.symbol for p in alpaca_positions}
        # P.57 — index orders by id so an orphan OPEN trade can be matched
        # back to its OWN order to tell "never filled / rejected" apart
        # from "filled then closed externally".
        orders_by_id = {str(getattr(o, "id", "")): o for o in alpaca_orders}

        inserted = 0
        external_closed = 0
        # P.107 — rows stranded on a previous broker account by a key swap.
        orphaned_account_changed = 0
        canceled = 0
        entry_fills = 0
        exits_closed = 0

        # P.79 R5 — ids of LIQUIDATION orders the executor/kill-switch minted
        # via close_position / close_all_positions. Their fill id is never
        # persisted on the trade row (the row is updated by its ENTRY id), so
        # without this Direction-1 would ingest each close order as a phantom
        # RECONCILED SELL "trade" that pollutes history + realized-pnl reads.
        liquidation_ids = set(getattr(self.alpaca, "liquidation_order_ids", set()) or set())
        # P.90 review — merge with the PERSISTED set (survives restarts;
        # the live AlpacaClient set is memory-only, and after a restart an
        # empty set made the B3 own-order filter reject this install's own
        # liquidation close fills). Persist the union, bounded to the most
        # recent 500 ids (the 7-day order window makes older ids inert).
        # P.101 review 8 — True for a pass whose read of the saved ids
        # failed: `liquidation_ids` then holds only this process's closes.
        _liq_ids_unread = False
        if self.engine_state_repo is not None:
            if not self._liq_ids_loaded:
                # P.101 review 8 — marked loaded only once the read succeeds.
                # The flag used to be set before the read, so one failed read
                # (a locked database at boot) was never retried: the saved ids
                # stayed unknown for the life of the process, and the first
                # close it sent wrote its own ids OVER the saved history. A
                # failed read is now retried on the next pass.
                try:
                    stored = await self.engine_state_repo.get(
                        "reconciler_liquidation_order_ids"
                    )
                except Exception as e:
                    log.warning("reconciler.liq_ids_load_err", err=str(e))
                    # P.101 review 9 — counted; audited once per ET day
                    # from the LIQ_IDS_UNREAD_PASSES-th failure in a row.
                    await self._note_liq_ids_unread(e)
                else:
                    self._liq_ids_loaded = True
                    if isinstance(stored, list):
                        # Preserve the persisted ORDER (oldest first) so the
                        # trim below keeps the most recent ids.
                        self._liq_id_order = [str(x) for x in stored if x]
                        self._persisted_liq_ids = set(self._liq_id_order)
            _liq_ids_unread = not self._liq_ids_loaded
            new_ids = liquidation_ids - self._persisted_liq_ids
            liquidation_ids |= self._persisted_liq_ids
            # P.101 review 8 — nothing is saved while the saved list is
            # unread (the write replaces the whole list). This process's ids
            # stay in the broker client's set and are saved on the first
            # pass whose read succeeds.
            if new_ids and not _liq_ids_unread:
                # P.91 Batch 5 review — keep INSERTION order, not
                # lexicographic. `sorted(...)[-500:]` kept the 500 hex-largest
                # UUIDs, so once the lifetime close count passed 500 it
                # evicted RECENT liquidation ids at random and Direction-1
                # began re-ingesting this install's own closes as phantom
                # external trades after the next restart.
                # P.101 review 9 — the in-memory mirror moves only once the
                # write succeeds. It used to move first, so one failed write
                # (a locked database) marked the new ids saved: no later pass
                # wrote them and a restart lost them. They are retried on the
                # next pass.
                _order = (self._liq_id_order + sorted(new_ids))[-500:]
                try:
                    await self.engine_state_repo.set(
                        "reconciler_liquidation_order_ids",
                        list(_order),
                    )
                except Exception as e:
                    log.warning("reconciler.liq_ids_persist_err", err=str(e))
                else:
                    self._liq_id_order = _order
                    self._persisted_liq_ids = set(_order)

        # P.101 review 9 — Direction 2 leaves a flat position's row for a
        # later pass while the saved ids are unread (bounded; see there).
        _defer_orphan_close = (
            _liq_ids_unread
            and getattr(self, "_liq_unread_streak", 0)
            < self.LIQ_IDS_UNREAD_PASSES
        )

        # P.90 B5 — this install's coid prefix, for recognizing OUR OWN
        # stamped entry fills among the account's orders.
        try:
            from app.modules.market_data.alpaca_client import _instance_tag

            _tag = _instance_tag()
            _our_prefix = f"tra-{_tag}-" if _tag else None
        except Exception:
            _our_prefix = None
        _pos_qty_by_symbol = {
            p.symbol: abs(int(float(getattr(p, "qty", 0) or 0)))
            for p in alpaca_positions
        }

        # ── Direction 1: Alpaca → DB. Insert missing reconciled trades. ──
        # P.98 (review) — the order read above now spans ~37 days so OUR
        # long holds stay verifiable. Ingesting EXTERNAL fills keeps the
        # scope it had before: a time-bounded read used to cover 7 days, so
        # it is cut back to 7 days here (widening it would, on the first pass
        # after an upgrade, sweep a month of other installs' shared-account
        # fills into the trade log); a broker that ignores the bound returned
        # everything before and still does.
        from datetime import timedelta as _td_ingest

        _ingest_cutoff = (
            datetime.now(UTC).replace(tzinfo=None) - _td_ingest(days=7)
            if _bounded_read
            else None
        )
        for o in alpaca_orders:
            if _ingest_cutoff is not None:
                _submitted = self._naive_utc(getattr(o, "submitted_at", None))
                if _submitted is not None and _submitted < _ingest_cutoff:
                    continue
            # Only ingest fully-filled trades; partials are noisy.
            if o.status not in {"filled", "closed"}:
                continue
            if o.filled_avg_price is None or o.filled_at is None:
                continue
            # P.79 R5 — skip a known close/liquidation order (not a real entry).
            if str(getattr(o, "id", "")) in liquidation_ids:
                continue
            existing = await self.trades.get_by_alpaca_order_id(o.id)
            if existing is not None:
                continue
            # P.89 — attribute the fill to the SYSTEM that placed it (the
            # shared paper account carries multiple installs' activity).
            origin = _origin_label(
                getattr(o, "client_order_id", None),
                own_account=self.own_account,
            )
            # P.90 B5 — OUR OWN stamped entry fill with no book row (a
            # crash between broker submit and DB insert): ingest as an
            # OPEN, MANAGED trade with a conservative default horizon so
            # the max-hold sweep closes it — never as an inert RECONCILED
            # row that rides forever with no stop/target/horizon. Guards
            # mirror Direction-3: the live position must exist with the
            # exact qty, and no later filled opposite-side order (else
            # the position is not provably still this fill's).
            _coid_o = str(getattr(o, "client_order_id", "") or "")
            if (
                _our_prefix is not None
                and _coid_o.startswith(_our_prefix)
                and _pos_qty_by_symbol.get(o.symbol) == int(o.qty)
            ):
                _close_side = (
                    "sell" if str(o.side).upper() == "BUY" else "buy"
                )
                _entry_at = self._naive_utc(o.filled_at)
                _later_close = False
                for o2 in alpaca_orders:
                    if (
                        getattr(o2, "symbol", None) != o.symbol
                        or _close_side
                        not in str(getattr(o2, "side", "")).lower()
                        or str(getattr(o2, "status", ""))
                        not in ("filled", "closed")
                    ):
                        continue
                    fa = getattr(o2, "filled_at", None)
                    if (
                        fa is not None
                        and self._naive_utc(fa) > _entry_at
                    ):
                        _later_close = True
                        break
                if not _later_close:
                    try:
                        await self.trades.bulk_insert_reconciled([{
                            "symbol": o.symbol,
                            "side": o.side,
                            "entry_time": o.filled_at,
                            "entry_price": float(o.filled_avg_price),
                            "qty": int(o.qty),
                            # P.91 Batch 4 review R6 — tag the book this
                            # position really belongs to. Falls back to
                            # "PAPER" (the pre-review value) when the mode
                            # is unknown, so the row is never left with a
                            # NULL source that every scoped read would drop.
                            "source": self.mode or "PAPER",
                            "status": "OPEN",
                            "alpaca_order_id": o.id,
                            "sm_state": "ENTERED",
                            "max_hold_seconds": 4 * 3600,
                            "signal_tags": [
                                "orphan_ingested_open",
                                f"origin:{origin}",
                            ],
                        }])
                        inserted += 1
                        log.warning(
                            "reconciler.own_fill_ingested_open",
                            order_id=o.id,
                            symbol=o.symbol,
                            qty=int(o.qty),
                        )
                        await self._audit(
                            "RECONCILED_OWN_FILL_ADOPTED_OPEN",
                            {
                                "symbol": o.symbol,
                                "side": o.side,
                                "qty": int(o.qty),
                                "price": float(o.filled_avg_price),
                                "order_id": str(o.id),
                                "note": (
                                    "our own entry fill had no book row "
                                    "(crash before persist) — adopted as "
                                    "OPEN with a default 4h horizon"
                                ),
                            },
                        )
                    except Exception as e:
                        log.debug(
                            "reconciler.own_adopt_dup_skip",
                            order_id=o.id,
                            err=str(e),
                        )
                    continue
            # P.91 Batch 5 - the operator's own pre-existing history on
            # their own account. Not ours to adopt into the trade log.
            if self._skip_pre_watermark(o, _coid_o, _our_prefix):
                continue
            # P.101 review 8 — with the saved close ids unread, this fill may
            # be one of this install's own closes from before the restart
            # (close_position orders carry no tra- stamp). Booking it would
            # write a permanent "external" row and audit for our own close;
            # wait for a pass that can read the ids.
            if _liq_ids_unread:
                continue
            payload: dict[str, Any] = {
                "symbol": o.symbol,
                "side": o.side,
                "entry_time": o.filled_at,
                "entry_price": float(o.filled_avg_price),
                "qty": int(o.qty),
                "source": "RECONCILED",
                "status": "RECONCILED",
                "alpaca_order_id": o.id,
                "reason": "RECONCILED_FROM_ALPACA",
                "sm_state": "RECONCILED",
                "signal_tags": [f"origin:{origin}"],
            }
            try:
                await self.trades.bulk_insert_reconciled([payload])
                inserted += 1
            except Exception as e:
                # IntegrityError on UNIQUE alpaca_order_id is the expected
                # race-condition path — silently absorb.
                log.debug("reconciler.dup_skip", order_id=o.id, err=str(e))
                continue
            # P.80 — surface external account activity (another install's
            # fill / a liquidation this process didn't mint) in the audit
            # log + LIVE DECISIONS. On the SHARED built-in paper account
            # this is exactly the "why did my equity move?" answer the
            # operator never had.
            log.info(
                "reconciler.external_fill_ingested",
                order_id=o.id,
                symbol=o.symbol,
                side=o.side,
                qty=int(o.qty),
                price=float(o.filled_avg_price),
            )
            await self._audit(
                "RECONCILED_EXTERNAL_FILL",
                {
                    "symbol": o.symbol,
                    "side": o.side,
                    "qty": int(o.qty),
                    "price": float(o.filled_avg_price),
                    "order_id": str(o.id),
                    "client_order_id": str(getattr(o, "client_order_id", "") or ""),
                    # P.89 — WHICH system placed it (parsed from the
                    # tra-<instance8>- client_order_id stamp).
                    "origin_system": origin,
                    "filled_at": (
                        o.filled_at.isoformat()
                        if isinstance(o.filled_at, datetime)
                        else str(o.filled_at)
                    ),
                    "note": "external account activity — not this bot's decision",
                },
            )

        # ── Direction 2: DB ↔ Alpaca fill sync + orphan close. ──
        #
        # P.80 — the trade-updates stream cannot be the only authority (it
        # never connected before P.102, and a live one still drops events
        # across reconnects), so the ORDER RECORD is the
        # source of truth here: recover missed entry fills, close trades from
        # filled bracket child legs, and mark NEVER_FILLED only on broker
        # evidence. sm_state alone is NEVER grounds to cancel a trade — the
        # old `sm_state == "PENDING_FILL"` stamp erased five genuinely-filled
        # round-trips (net +$525.27) over July 15-17 2026.
        #
        # P.103 (G1) — only THIS mode's book. The trades table is one file
        # across DEMO/PAPER/LIVE, and this account's broker holds none of
        # another mode's positions: unscoped, the first LIVE pass after a
        # switch booked every stale PAPER row CLOSED with a made-up exit
        # (the paper position still open at the paper broker). An unknown
        # mode keeps the old unscoped read (never `source=None`: test
        # doubles lack the keyword).
        # P.107 — did the broker ACCOUNT change since the last pass? If so,
        # rows opened on the previous account are absent from this one for
        # a reason that has nothing to do with them being closed.
        _account_changed = await self._detect_account_change()

        _book = self.mode if self.mode in ("PAPER", "LIVE") else None
        open_trades = (
            await self.trades.list_open(source=_book)
            if _book is not None
            else await self.trades.list_open()
        )
        await self._fetch_out_of_window_orders(
            open_trades, orders_by_id, alpaca_orders
        )
        for t in open_trades:
            if self._close_running(t):
                # P.101 review 6 — close() books this row itself; the next
                # pass reconciles it if that close does not finish.
                continue
            own = orders_by_id.get(str(getattr(t, "alpaca_order_id", "") or ""))
            own_status = str(getattr(own, "status", "")).lower() if own else ""
            pending = getattr(t, "sm_state", None) == "PENDING_FILL"
            try:
                own_filled_qty = (
                    float(getattr(own, "filled_qty", 0) or 0) if own else 0.0
                )
            except (TypeError, ValueError):
                own_filled_qty = 0.0

            # (a) P.57/P.80 — the entry order TERMINALLY never filled
            # (canceled / rejected / expired with ZERO fill). Broker evidence
            # only; runs regardless of positions (a same-symbol position on
            # the shared account may belong to another install).
            if (
                own is not None
                and own_status in self.TERMINAL_NO_FILL
                and not getattr(own, "filled_avg_price", None)
                and getattr(own, "filled_at", None) is None
                and own_filled_qty <= 0
            ):
                reason = (
                    "ORDER_REJECTED" if own_status == "rejected" else "NEVER_FILLED"
                )
                await self.trades.update_fields(
                    t.id,
                    status="CANCELED",
                    reason=reason,
                    exit_time=datetime.now(UTC).replace(tzinfo=None),
                    sm_state="CANCELED",
                )
                canceled += 1
                if self.broadcaster is not None:
                    self.broadcaster.publish(
                        "TRADES",
                        {
                            "id": t.id,
                            "symbol": t.symbol,
                            "status": "CANCELED",
                            "reason": reason,
                            "ts": datetime.now(UTC).isoformat(),
                        },
                    )
                await self._audit(
                    "TRADE_MARKED_NEVER_FILLED",
                    {
                        "trade_id": t.id,
                        "symbol": t.symbol,
                        "side": t.side,
                        "qty": int(getattr(t, "qty", 0) or 0),
                        "order_id": str(getattr(t, "alpaca_order_id", "") or ""),
                        "order_status": own_status,
                        "reason": reason,
                    },
                )
                continue

            # (b) P.80 — ENTRY-FILL RECOVERY. The order filled at the broker
            # but the fill event never arrived (dead stream) → finalize the
            # entry exactly like handle_fill's entry branch would have.
            entry_px = float(getattr(t, "entry_price", 0) or 0.0)
            # P.98 B2 — the entry-leg bps known to THIS pass: whatever the
            # row already carries (a stream-delivered fill measured by
            # handle_fill), replaced below when this pass recovers the
            # entry itself (`t` is the pre-pass snapshot and would not see
            # its own fresh write).
            entry_slip_bps = getattr(t, "slippage_bps", None)
            # P.99 review — an entry that ENDED (canceled / expired) after a
            # PARTIAL fill holds the filled shares, and Alpaca may leave its
            # filled_at empty. Book those shares as the position too; the qty
            # correction below sets the row to the filled amount.
            terminal_partial = (
                own_status in self.TERMINAL_NO_FILL and own_filled_qty > 0
            )
            if (
                not pending
                and own is not None
                and getattr(own, "filled_avg_price", None)
                and (
                    (
                        own_status in {"filled", "closed"}
                        and getattr(own, "filled_at", None) is not None
                    )
                    or terminal_partial
                )
            ):
                # P.101 review M5 — a row the stream already flipped to ENTERED
                # on a partial, whose order then finished while the stream was
                # silent, never reached the true-up: the worst-case booking
                # stayed on the LIVE daily risk budget all day. The executor's
                # true-up is idempotent (a settled order is no longer booked),
                # so re-sending it every pass costs nothing.
                try:
                    _done_qty = int(float(getattr(own, "filled_qty", 0) or 0))
                except (TypeError, ValueError):
                    _done_qty = 0
                if _done_qty <= 0:
                    _done_qty = int(getattr(t, "qty", 0) or 0)
                await self._notify_entry_fill(
                    str(getattr(t, "alpaca_order_id", "") or ""),
                    float(own.filled_avg_price),
                    _done_qty,
                    bool(terminal_partial),
                )
            if (
                pending
                and own is not None
                and getattr(own, "filled_avg_price", None)
                and (
                    (
                        own_status in {"filled", "closed"}
                        and getattr(own, "filled_at", None) is not None
                    )
                    or terminal_partial
                )
            ):
                # P.82 — the row's entry_price is still the INTENDED price
                # here (set at submit); capture it before the broker-fill
                # overwrite so realized entry slippage can be recorded.
                intended_px = entry_px
                entry_px = float(own.filled_avg_price)
                # P.90 C2 — correct the row's qty to the broker's actual
                # filled amount on a PARTIAL entry (the old path kept the
                # INTENDED qty, overstating downstream P&L).
                _rec_fields: dict = {
                    "entry_price": entry_px,
                    "sm_state": "ENTERED",
                }
                try:
                    _fq = int(float(getattr(own, "filled_qty", 0) or 0))
                    if _fq > 0 and _fq != int(getattr(t, "qty", 0) or 0):
                        _rec_fields["qty"] = _fq
                        log.warning(
                            "reconciler.partial_entry_qty_corrected",
                            trade_id=t.id,
                            intended=int(getattr(t, "qty", 0) or 0),
                            filled=_fq,
                        )
                except Exception:
                    pass
                await self.trades.update_fields(t.id, **_rec_fields)
                entry_fills += 1
                pending = False
                try:
                    _filled_total = int(float(getattr(own, "filled_qty", 0) or 0))
                except (TypeError, ValueError):
                    _filled_total = 0
                if _filled_total <= 0:
                    _filled_total = int(getattr(t, "qty", 0) or 0)
                await self._notify_entry_fill(
                    str(getattr(t, "alpaca_order_id", "") or ""),
                    entry_px,
                    _filled_total,
                    bool(terminal_partial),
                )
                _measured = await self._record_entry_slippage(
                    t, intended_px=intended_px, fill_px=entry_px, order=own
                )
                if _measured is not None:
                    entry_slip_bps = _measured
                log.info(
                    "reconciler.entry_fill_recovered",
                    trade_id=t.id,
                    symbol=t.symbol,
                    entry_price=entry_px,
                )
                if self.broadcaster is not None:
                    self.broadcaster.publish(
                        "TRADES",
                        {
                            "id": t.id,
                            "symbol": t.symbol,
                            "status": "OPEN",
                            "entry_price": entry_px,
                            "event": "FILL",
                            "ts": datetime.now(UTC).isoformat(),
                        },
                    )
                await self._audit(
                    "RECONCILED_ENTRY_FILL",
                    {
                        "trade_id": t.id,
                        "symbol": t.symbol,
                        "side": t.side,
                        "qty": int(getattr(t, "qty", 0) or 0),
                        "entry_price": entry_px,
                        "order_id": str(getattr(t, "alpaca_order_id", "") or ""),
                    },
                )
                # fall through — the exit leg may ALSO have filled already
                # (the July-17 AAPL case: entry 13:45, stop leg 13:51, both
                # missed by the dead stream).

            # (c) P.80 — EXIT-CLOSE RECOVERY. A bracket child leg filled →
            # close with the REAL leg fill (pnl + TARGET/STOP), no estimate.
            if not pending and own is not None:
                hit = self._filled_exit_leg(
                    own,
                    entry_px=entry_px,
                    is_buy=(t.side or "").upper() == "BUY",
                )
                if hit is not None:
                    leg, reason = hit
                    exit_px = float(leg.filled_avg_price)
                    qty = int(getattr(t, "qty", 0) or 0)
                    sign = 1.0 if (t.side or "").upper() == "BUY" else -1.0
                    pnl = (exit_px - entry_px) * qty * sign
                    denom = entry_px * qty
                    # P.98 B2 — measured EXIT slippage: the leg's real fill
                    # against the row's own bracket level (stop_price for
                    # STOP, target_price for TARGET), signed by the EXIT
                    # side (opposite the entry). NULL when the leg could
                    # only be classified CLOSE (no reference) or the level
                    # is missing — never fabricated.
                    exit_side = "SELL" if sign > 0 else "BUY"
                    exit_slip_bps = adverse_slippage_bps(
                        exit_side, self._bracket_exit_reference(t, reason), exit_px
                    )
                    # P.102 — `t` is the pass-start snapshot; the live trade
                    # stream's handle_fill may have closed this row since.
                    if not await close_trade_if_open(
                        self.trades,
                        t.id,
                        exit_time=self._naive_utc(getattr(leg, "filled_at", None)),
                        exit_price=exit_px,
                        pnl=round(pnl, 2),
                        pnl_pct=(pnl / denom) if denom else 0.0,
                        reason=reason,
                        status="CLOSED",
                        sm_state="CLOSED",
                        exit_slippage_bps=exit_slip_bps,
                        realized_slippage_bps_round_trip=round_trip_slippage_bps(
                            entry_slip_bps, exit_slip_bps
                        ),
                    ):
                        continue
                    exits_closed += 1
                    log.info(
                        "reconciler.exit_close_recovered",
                        trade_id=t.id,
                        symbol=t.symbol,
                        exit_price=exit_px,
                        pnl=round(pnl, 2),
                        reason=reason,
                    )
                    if self.broadcaster is not None:
                        self.broadcaster.publish(
                            "TRADES",
                            {
                                "id": t.id,
                                "symbol": t.symbol,
                                "exit_price": exit_px,
                                "pnl": round(pnl, 2),
                                "reason": reason,
                                "status": "CLOSED",
                                "event": "CLOSE",
                                "ts": datetime.now(UTC).isoformat(),
                            },
                        )
                    await self._audit(
                        "RECONCILED_TRADE_CLOSED",
                        {
                            "trade_id": t.id,
                            "symbol": t.symbol,
                            "side": t.side,
                            "qty": qty,
                            "entry_price": entry_px,
                            "exit_price": exit_px,
                            "pnl": round(pnl, 2),
                            "reason": reason,
                            "order_id": str(getattr(t, "alpaca_order_id", "") or ""),
                            "recovered_from": "broker_order_history",
                        },
                    )
                    await self._notify_close(t.id)
                    continue

            # (d) P.80 — still PENDING_FILL with no broker evidence either
            # way: a working resting limit (status new/accepted) correctly
            # stays OPEN — it may still fill; an order MISSING from the
            # list_orders window is unverifiable → leave OPEN + warn ONCE
            # (never guess a cancel the broker didn't confirm).
            if pending:
                if own is None and t.id not in self._warned_missing_order:
                    self._warned_missing_order.add(t.id)
                    log.warning(
                        "reconciler.order_not_in_window",
                        trade_id=t.id,
                        symbol=t.symbol,
                        order_id=str(getattr(t, "alpaca_order_id", "") or ""),
                    )
                continue

            # (e) ENTERED with the position still on the book → nothing to do.
            if t.symbol in alpaca_position_symbols:
                continue
            # P.101 review 9 — with the saved close ids unread, a close this
            # install sent before a restart cannot be recognised below: the
            # row would be booked from a quote, or with no price, and no
            # later pass corrects a closed row. Leave it for the next pass,
            # which reads the ids again. This stops after
            # LIQ_IDS_UNREAD_PASSES failed reads in a row, so a realized loss
            # is not kept out of the daily-loss breaker for long.
            if _defer_orphan_close:
                log.info(
                    "reconciler.orphan_close_deferred_ids_unread",
                    trade_id=t.id,
                    symbol=t.symbol,
                )
                continue
            # P.107 — the broker ACCOUNT changed on this pass. This row's
            # symbol is absent because we are looking at a DIFFERENT
            # account, not because the position closed: it is still open
            # where it was opened, and this install can no longer see,
            # stop, target or flatten it. Booking a quote-mid exit here
            # would write a realized P&L no fill ever produced, and that
            # number is permanent — it feeds realized_pnl_today, the
            # daily-loss breaker, the equity curve and every stat. Stamp a
            # DISTINCT terminal state with NO price and NO pnl instead, so
            # the row also stops occupying the open book (leaving it OPEN
            # would let the max-hold sweep liquidate a same-symbol position
            # on the NEW account that this bot never opened).
            if _account_changed:
                await self.trades.update_fields(
                    t.id,
                    exit_time=datetime.now(UTC).replace(tzinfo=None),
                    reason="ORPHANED_ACCOUNT_CHANGED",
                    status="CLOSED",
                    sm_state="CLOSED",
                )
                orphaned_account_changed += 1
                log.warning(
                    "reconciler.orphaned_account_changed",
                    trade_id=t.id,
                    symbol=t.symbol,
                    qty=getattr(t, "qty", None),
                    side=getattr(t, "side", None),
                )
                if self.audit_logger is not None:
                    with contextlib.suppress(Exception):
                        await self.audit_logger.record(
                            action="RECONCILED_ORPHANED_ACCOUNT_CHANGED",
                            user="system",
                            payload={
                                "trade_id": t.id,
                                "symbol": t.symbol,
                                "qty": getattr(t, "qty", None),
                                "side": getattr(t, "side", None),
                                "mode": self.mode,
                                "note": (
                                    "the broker account changed (key swap). "
                                    "This position was NOT closed and has NO "
                                    "recorded exit price or P&L - it is still "
                                    "open on the previous account, where this "
                                    "app can no longer manage it. Close it "
                                    "there."
                                ),
                            },
                        )
                await self._notify_close(t.id)
                continue
            # P.56 — resolve the close fill so the orphan-close records
            # a real pnl instead of a bare CLOSED stamp (which left
            # pnl/exit_price NULL → dashboard P&L 0, blank graph,
            # breaker blind). Match the most-recent filled order on the
            # symbol with the side OPPOSITE the entry (the close leg).
            # P.90 B3 — own-order filter: this process's recorded
            # liquidation orders are provably ours; anything else must
            # be the trade's own parent or carry our tra- stamp.
            exit_px = self._resolve_exit_price(
                t, alpaca_orders, own_ids=liquidation_ids
            )
            estimated = False
            if exit_px is None:
                try:
                    q = await self.alpaca.get_quote(t.symbol)
                    # P.57 — a FRESH quote mid is a real mark. P.71 — otherwise
                    # use the STALE mid as a last-resort ESTIMATED mark (flagged
                    # `_EST`) rather than leaving pnl NULL — a best-available
                    # mark beats under-counting realized P&L. Require a TWO-SIDED
                    # book: a one-sided quote's `mid` is HALF the true value
                    # (bid or ask == 0) and would fabricate a ~50%-off pnl.
                    if q is not None and q.two_sided:
                        exit_px = float(q.mid)
                        estimated = not q.is_fresh()
                except Exception:
                    pass

            fields: dict[str, Any] = {
                "exit_time": datetime.now(UTC).replace(tzinfo=None),
                "reason": (
                    "RECONCILED_EXTERNAL_EST" if estimated else "RECONCILED_EXTERNAL"
                ),
                "status": "CLOSED",
                "sm_state": "CLOSED",
            }
            if exit_px is not None:
                entry_px = float(getattr(t, "entry_price", 0) or 0.0)
                qty = int(getattr(t, "qty", 0) or 0)
                sign = 1.0 if t.side == "BUY" else -1.0
                pnl = (exit_px - entry_px) * qty * sign
                denom = entry_px * qty
                fields["exit_price"] = exit_px
                fields["pnl"] = round(pnl, 2)
                fields["pnl_pct"] = (pnl / denom) if denom else 0.0
            else:
                # P.64.C — the orphan closed but no exit price could be
                # resolved → pnl stays NULL (P&L understated). Log enough to
                # reconcile by hand. (A TRADES broadcast still fires below so
                # the close is visible, and P.80's RECONCILED_TRADE_CLOSED
                # audit row below records the null-pnl close too.)
                log.warning(
                    "reconciler.close_no_exit_price",
                    trade_id=t.id,
                    symbol=t.symbol,
                    side=t.side,
                    entry_price=getattr(t, "entry_price", None),
                    qty=getattr(t, "qty", None),
                )
            # P.102 — conditional, as in (c): the stream may have closed it.
            if not await close_trade_if_open(self.trades, t.id, **fields):
                continue
            external_closed += 1
            if self.broadcaster is not None:
                self.broadcaster.publish(
                    "TRADES",
                    {
                        "id": t.id,
                        "symbol": t.symbol,
                        "status": "CLOSED",
                        "reason": "RECONCILED_EXTERNAL",
                        "exit_price": exit_px,
                        "pnl": fields.get("pnl"),
                        "ts": datetime.now(UTC).isoformat(),
                    },
                )
            await self._audit(
                "RECONCILED_TRADE_CLOSED",
                {
                    "trade_id": t.id,
                    "symbol": t.symbol,
                    "side": t.side,
                    "qty": int(getattr(t, "qty", 0) or 0),
                    "entry_price": float(getattr(t, "entry_price", 0) or 0.0),
                    "exit_price": exit_px,
                    "pnl": fields.get("pnl"),
                    "reason": fields["reason"],
                    "order_id": str(getattr(t, "alpaca_order_id", "") or ""),
                    "recovered_from": "position_closed_externally",
                },
            )
            await self._notify_close(t.id)

        if inserted or external_closed or canceled or entry_fills or exits_closed:
            log.info(
                "reconciler.tick",
                inserted=inserted,
                entry_fills=entry_fills,
                exits_closed=exits_closed,
                external_closed=external_closed,
                canceled=canceled,
            )
        # ── Direction 3 (P.89): broker-held-but-book-closed orphans. ──
        #
        # The phantom-close class: paper.close() used to persist CLOSED
        # even when the broker never received the sell (a LUNR position
        # sat naked for 9 days behind a "closed" row and ate a −14% gap).
        # close() now fails loud, but any orphan created BEFORE the fix —
        # or by a crash between the broker call and the persist — must be
        # detected: a live position whose symbol has NO open row, whose
        # basis matches OUR OWN closed row's entry order, and for which
        # the order window shows NO filled sell after entry, gets its row
        # RE-OPENED so the max-hold sweep resumes managing (and retrying
        # the close on) a position the book had forgotten.
        readopted = 0
        open_symbols = {t.symbol for t in open_trades}
        for pos in alpaca_positions:
            try:
                if pos.symbol in open_symbols:
                    continue
                pos_qty = abs(int(float(getattr(pos, "qty", 0) or 0)))
                if pos_qty <= 0:
                    continue
                # No filled SELL for this symbol in the order window means
                # nothing ever flattened it. (A later sell — even partial —
                # means the position may be another install's re-entry on
                # the shared account: leave it alone.)
                sold_after: dict[str, bool] = {}
                candidate = None
                recent = await self.trades.list_recent(limit=200)
                # P.102 — a row on this symbol written DURING this pass
                # (typically the live trade stream booking a bracket
                # stop/target) is newer than `alpaca_positions`, so "the
                # broker still holds it" is unproven: without this the
                # just-closed row was re-OPENED with its pnl wiped. Skip the
                # whole position, not just that row — an older row would slip
                # through, as `sold_after` does not see bracket legs. The next
                # pass re-reads the broker.
                if any(
                    getattr(t, "symbol", None) == pos.symbol
                    and (_touched := _naive(getattr(t, "updated_at", None)))
                    is not None
                    and _touched >= pass_started
                    for t in recent
                ):
                    continue
                for t in recent:
                    # P.90 B5 — widened to CANCELED rows: a resting entry
                    # the book marked CANCELED can fill LATER at the
                    # broker (a delayed limit fill), leaving a live
                    # position behind a canceled row — the same naked-
                    # orphan class as the phantom close. The
                    # own-order-filled guard below is what proves it.
                    if (
                        getattr(t, "symbol", None) != pos.symbol
                        or getattr(t, "status", None)
                        not in ("CLOSED", "CANCELED")
                        or int(getattr(t, "qty", 0) or 0) != pos_qty
                        or str(getattr(t, "source", "")) not in ("PAPER", "LIVE")
                        # P.103 (G1) — never re-open another mode's row
                        # against this account's position.
                        or (_book is not None and str(getattr(t, "source", "")) != _book)
                    ):
                        continue
                    own = orders_by_id.get(
                        str(getattr(t, "alpaca_order_id", "") or "")
                    )
                    if own is None or not getattr(own, "filled_avg_price", None):
                        continue
                    entry_naive = _naive(getattr(t, "entry_time", None))
                    if entry_naive is None:
                        continue
                    if pos.symbol not in sold_after:
                        hits = False
                        # P.101 review 7 — a SELL row is closed by a BUY. Only
                        # sells were scanned, so a short's own buy-to-cover,
                        # working or filled, was never seen and the row came
                        # back OPEN under it (the review 6 hole, for shorts).
                        # Scan the row's closing side too. A sell still counts
                        # for every row, so no row blocked before is re-opened
                        # now; a side that is not BUY scans both.
                        _sale_sides = (
                            ("sell",)
                            if str(getattr(t, "side", "") or "").upper() == "BUY"
                            else ("sell", "buy")
                        )
                        for o in alpaca_orders:
                            _o_side = str(getattr(o, "side", "")).lower()
                            if (
                                getattr(o, "symbol", None) != pos.symbol
                                or not any(s in _o_side for s in _sale_sides)
                            ):
                                continue
                            _st = str(getattr(o, "status", "")).lower()
                            if _st in ("filled", "closed"):
                                fa = _naive(getattr(o, "filled_at", None))
                                if fa is not None and fa > entry_naive:
                                    hits = True
                                    break
                                continue
                            # P.101 review 6 — this install's own close, still
                            # working (queued after hours, or not yet filled),
                            # is a sale too. Re-opening the row under it let
                            # the next close send a second one; both filled.
                            # P.101 review 8 — while the saved close ids are
                            # unread, a working order here cannot be proven
                            # someone else's, so it counts too; a later pass
                            # reads the ids again.
                            if (
                                (
                                    _liq_ids_unread
                                    or str(getattr(o, "id", "") or "")
                                    in liquidation_ids
                                )
                                and _st not in self.TERMINAL_NO_FILL
                            ):
                                sa = _naive(getattr(o, "submitted_at", None))
                                if sa is None or sa > entry_naive:
                                    hits = True
                                    break
                        sold_after[pos.symbol] = hits
                    if sold_after[pos.symbol]:
                        break
                    candidate = t
                    break
                if candidate is None:
                    continue
                # P.90 C10 — stamp the row so its eventual forced close is
                # separable from a routine time exit (reason
                # ORPHAN_RECOVERED, excluded from strategy expectancy): a
                # 9-day naked orphan says nothing about the strategy's edge.
                tags = list(getattr(candidate, "signal_tags", None) or [])
                if "orphan_readopted" not in tags:
                    tags.append("orphan_readopted")
                # P.90 B5 — a re-adopted CANCELED row's entry_price is
                # still the INTENDED price; use the broker's real fill.
                _own_order = orders_by_id.get(
                    str(getattr(candidate, "alpaca_order_id", "") or "")
                )
                _fill_px = float(
                    getattr(_own_order, "filled_avg_price", 0) or 0
                )
                # P.99 — say which door the orphan came through: a CANCELED
                # row means the book gave up on an entry that filled after
                # all; a CLOSED row means a close that never executed.
                prior_status = str(getattr(candidate, "status", "") or "")
                await self.trades.update_fields(
                    int(candidate.id),
                    status="OPEN",
                    sm_state="ENTERED",
                    exit_time=None,
                    exit_price=None,
                    pnl=None,
                    pnl_pct=None,
                    reason=None,
                    signal_tags=tags,
                    **({"entry_price": _fill_px} if _fill_px > 0 else {}),
                )
                readopted += 1
                log.error(
                    "reconciler.orphan_position_readopted",
                    trade_id=int(candidate.id),
                    symbol=pos.symbol,
                    qty=pos_qty,
                )
                await self._audit(
                    "RECONCILED_ORPHAN_READOPTED",
                    {
                        "trade_id": int(candidate.id),
                        "symbol": pos.symbol,
                        "qty": pos_qty,
                        "prior_status": prior_status,
                        "note": (
                            "broker still holds this position but the book "
                            "had marked its entry canceled (the entry filled "
                            "after all) — row re-opened so the bot manages it"
                            if prior_status == "CANCELED"
                            else "broker still holds this position but the "
                            "book had closed it (a close that never "
                            "executed) — row re-opened so the bot resumes "
                            "managing it"
                        ),
                    },
                )
            except Exception as e:
                log.warning(
                    "reconciler.orphan_check_err",
                    symbol=getattr(pos, "symbol", None),
                    err=str(e),
                )

        return {
            "inserted": inserted,
            "entry_fills": entry_fills,
            "exits_closed": exits_closed,
            "external_closed": external_closed,
            "canceled": canceled,
            "readopted": readopted,
            "orphaned_account_changed": orphaned_account_changed,
            "errors": 0,
        }
