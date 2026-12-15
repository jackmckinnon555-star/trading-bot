"""Kill switch — single-call destructor for an in-flight trading session.

Sequence:
  1. Cancel open orders at the broker (own orders when the book is known).
  2. Close positions at the broker (own positions when the book is known).
  3. Set engine.killed=True; persist `kill_paused=True` to engine_state.
  4. Broadcast HEALTH event.
  5. Verify positions flat. If any remain, retry close once before reporting.

P.90 A4 — OWN-BOOK SCOPING. The shared paper account (the built-in key)
carries multiple installs' positions. The original account-wide
`cancel_all_orders` + `close_all_positions` therefore flattened EVERY
install's book whenever any one install's kill fired — and on June 24 a
kill triggered by ANOTHER install's losses did exactly that. When a
`trades_repo` is provided, the kill switch now:
  • closes only positions with an OPEN row in THIS install's trades
    table, per-symbol with the row's own qty;
  • cancels only open orders stamped with this install's
    `tra-<instance8>-` client_order_id prefix OR whose symbol has an
    own OPEN row (covers pre-p48.2 unstamped orders).
Without a repo (legacy construction, test doubles) the account-wide
behavior is preserved — correct for an install on its OWN account.

P.100 P0.2 — THE FLATTEN SURVIVES A HANG. The sequence above cancelled the
protective legs of EVERY symbol first and only then closed the rows one at
a time, with no deadline on any broker call. A hang on row 1 meant rows
2..N were never submitted — naked positions, after this app had already
removed their broker-side protection — and the kill endpoint never
returned. Now:
  • the kill STATE engages before any broker I/O (entry-blocking is local
    and free; flattening is remote and fallible — they must not share a
    fate);
  • cancels and closes INTERLEAVE per symbol, so a hang leaves every
    remaining position still protected by its live stop;
  • a timed-out close is never re-submitted (the call may well have
    reached the broker; re-closing a position that did close would open a
    short), and counts as UNVERIFIED instead;
  • a phase budget, checked BETWEEN rows and never mid-call, stops a
    genuinely stuck flatten loudly rather than hanging forever.

P.100 P0.3 — MODE SCOPING. `_own_book()` read every mode's OPEN rows, so a
LIVE kill would have submitted real-money closes for rows another mode
left open (on 2026-09 the operator's instance carried two stale PAPER
rows). The read is now scoped to the running mode; an unknown mode keeps
the unscoped read — a kill must never close NOTHING — but says so loudly
in the log and in its own result.

Idempotent: repeat-engage when already killed is a no-op.
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
from datetime import UTC, datetime

import structlog

from types import SimpleNamespace

from app.modules.market_data.alpaca_client import (
    AlpacaCircuitOpen,
    AlpacaClient,
    BrokerCallTimeout,
    _is_order_state_reject,
)

log = structlog.get_logger("executor.kill")


def _budget_s() -> float:
    """P.100 P0.2 — how long the whole flatten phase may take, floor 15s.

    A bounded, loud, partial flatten beats an unbounded silent hang — but
    the budget is judgement, not measurement (no real close has ever been
    timed against Alpaca's live endpoints from this app), so it is
    env-overridable and can never be set below a floor that would cut a
    healthy flatten short."""
    try:
        raw = os.environ.get("TRA_KILL_FLATTEN_BUDGET_S")
        v = float(raw) if raw not in (None, "") else 60.0
    except (TypeError, ValueError):
        v = 60.0
    return max(15.0, v)


KILL_FLATTEN_BUDGET_S: float = _budget_s()
# P.100 review S00 — extra seconds the residual entry-order sweep may use
# past the flatten budget: an entry that fills after a kill opens a NEW
# position, which is worth a few more seconds of an emergency request.
KILL_RESIDUAL_GRACE_S: float = 15.0
# P.101 review 14 — a partly filled entry whose cancel was just accepted
# is re-read up to this many times, this far apart, before its rest is
# taken as still working. Alpaca answers a cancel before the order
# leaves pending_cancel, and a pending_cancel order can still fill.
KILL_REST_CONFIRM_READS: int = 3
KILL_REST_CONFIRM_POLL_S: float = 0.25


# P.101 review 13 — not done_for_day: a GTC order in that state resumes the
# next session, so the kill cancels it like any working entry (the executor
# and the reconciler already leave it out).
_TERMINAL_NO_FILL = ("canceled", "cancelled", "expired", "rejected")


def kill_result_incomplete(counts: dict) -> bool:
    """P.100 P0.2 — True when a kill engaged but could NOT be proven flat.

    `positions_closed` counts SUBMISSIONS. A timed-out close is never
    re-submitted (re-closing a position that did close would open a short),
    and a blown phase budget leaves rows unattempted — both are positions
    whose state at the broker is unknown."""
    if not isinstance(counts, dict):
        return False
    # A call that landed while a flatten was still running says nothing about
    # the outcome; that flatten reports for itself.
    if counts.get("in_progress"):
        return False
    # When the OPEN-book read failed the switch returns own_rows=0 and
    # unverified=None — "nothing was supposed to close" is exactly what it
    # does NOT know.
    if counts.get("own_book_read_failed"):
        return True
    unverified = counts.get("unverified")
    if isinstance(unverified, int):
        return unverified > 0
    if "unverified" in counts:  # explicitly None — the verify could not run
        return bool(counts.get("own_rows"))
    return bool(
        counts.get("timeouts")
        or counts.get("not_attempted")
        or counts.get("budget_expired")
    )


class KillSwitch:
    def __init__(
        self,
        *,
        alpaca: AlpacaClient,
        engine_state_repo=None,
        broadcaster=None,
        trades_repo=None,
        executor=None,
        mode: str | None = None,
        audit_logger=None,
    ):
        self.alpaca = alpaca
        # P.100 verification V11 — the switch records its OWN incomplete
        # verdict, whoever engaged it. The drawdown throttle engages it with
        # no audit of its own, and an operator press that lands mid-flatten
        # returns `in_progress`, so a throttle-started flatten that ended
        # unverified used to be recorded by nobody.
        self.audit_logger = audit_logger
        # P.100 verification V12 — whether the engaged kill reached the store.
        self._kill_persisted = False
        self._kill_reason: str | None = None
        self.engine_state_repo = engine_state_repo
        self.broadcaster = broadcaster
        self.trades_repo = trades_repo
        # P.100 P0.3 — the running mode. The trades table is ONE file across
        # DEMO/PAPER/LIVE, so an unscoped OPEN-book read made a LIVE kill
        # submit real-money closes for another book's rows.
        self.mode = (str(mode).upper().strip() or None) if mode else None
        # P.91 Batch 5 §F — the PaperExecutor, whose `_order_index` maps
        # every order id WE submitted (bracket parents AND their
        # broker-generated child legs, P.57.A) to a trade. It is the only
        # way to recognize our own stop/take-profit legs: Alpaca stamps
        # our `tra-<tag>-` client_order_id on the PARENT only, so a
        # working leg is indistinguishable by coid from the operator's
        # own manual resting order. Rehydrated at boot and on
        # soft_restart so it survives a restart.
        self.executor = executor
        # P.91 Batch 7 second-pass review — set when the OPEN-book read
        # raised, so `engage()` can report an unknown outcome rather than a
        # confident "nothing to close".
        self._own_book_read_failed = False
        # P.100 P0.3 — set when the OPEN-book read could NOT be scoped to
        # one mode (no mode wired, or a repo double without the kwarg), so
        # the result can say the kill acted on every book's rows.
        self._own_book_unscoped = False
        self._killed = False
        self._engaging = False
        # P.101 review 7 — the reason of the flatten that is RUNNING (set
        # with `_engaging`). An operator re-press runs a flatten of its own
        # but keeps `_kill_reason`, so a press landing mid-retry was told
        # the breaker or throttle that engaged the kill had started it.
        self._flatten_reason: str | None = None
        self._lock = asyncio.Lock()
        # P.90 review — pause before each order-status verify attempt so
        # a market close order has a beat to fill (the old verify listed
        # positions with zero delay and immediately "retried"). Tests
        # zero this out.
        self._verify_delay_s = 1.0
        # P.100 review (unverified U1) — what the last flatten did with each
        # own row: ("submitted", close_order_id) / ("failed", None) /
        # ("timeout", None). An operator re-press of KILL re-attempts an
        # incomplete flatten from this record, so a close that TIMED OUT
        # (and may have landed) is never re-sent and a close that was
        # submitted is verified rather than duplicated.
        self._row_outcomes: dict[str, tuple[str, str | None]] = {}
        self._legacy_close_all_timed_out = False
        # P.100 review S01 — set by `_close_own_positions` when the broker's
        # circuit breaker refused the close (no order ever went out).
        self._last_close_circuit_refused = False
        # P.101 review 11 — set by `_settle_pending_entry` when the
        # broker's circuit breaker refused its read or cancel.
        self._last_settle_circuit_refused = False
        # P.101 review 12 — per settle: the entry is partly filled and its
        # remainder still working; and the cancels the settle landed.
        self._last_settle_still_working = False
        self._settle_cancels = 0
        # P.101 review 13 — rows whose entry was partly filled and whose
        # remainder was still working after the kill closed the filled part,
        # by row key. Kept across an operator re-press, which re-checks them.
        self._entry_rest_working: dict = {}
        # P.101 review 16 — per row whose entry the kill settled, tracked or
        # read: the most that entry is known to have filled, and the row
        # (its entry id: the residual sweep leaves that order to the per-row
        # report); per row, the qty the kill's latest close for it covered
        # (the qty it was sized from, before what the legs sold), sent or
        # sold by its legs. Shares the entry filled past that are
        # `_entry_rest_filled`, derived once per press after the verify (the
        # kill never sells them blind). All kept across a re-press.
        self._entry_rest_seen: dict[str, int] = {}
        self._rest_rows: dict = {}
        self._row_close_base: dict[str, int] = {}
        self._entry_rest_filled: dict[str, int] = {}
        # P.101 review 14 — the close row a PENDING_FILL row's close was
        # sent for (the qty that had filled), so a re-press verifies and
        # retries that close at the same qty, not the entry's ordered qty.
        self._row_close_rows: dict = {}
        # P.101 review 17 — rows whose entry the kill read after the row was
        # closed and could not read (or ran out of time to read): shares it
        # filled past what was closed would go unreported, so the row is
        # counted as not confirmed and a re-press reads the entry again.
        # Kept across a re-press.
        self._entry_unread: dict = {}
        # P.101 review 18 — shares a row's entry filled past what its trade
        # recorded when the trade was closed OUTSIDE the kill (by the app's
        # exit logic, its legs, the reconciler, another path): they may
        # still be held, or that close may have covered them (the legs cover
        # the whole entry). Reported as possibly held, never as 'not closed
        # by the kill' (which would send the operator to sell shares that
        # may not be there). Kept across a re-press.
        self._elsewhere_extra: dict[str, int] = {}
        # P.101 review 17 — the row `_row_still_open` last re-read (None when
        # it had nothing to re-read), so a row closed elsewhere is measured
        # against what the other path actually closed.
        self._last_reread_row = None
        # P.101 review 19 — the last `_guard_verdict_for` refused because the
        # stored close guards could not be read (no close is known to exist).
        self._last_guard_unread = False
        # P.101 review 17 — per settle: the entry reads as still working with
        # nothing filled, and it was not confirmed cancelled.
        self._last_settle_unfilled_working = False
        # P.101 review 14 — per press: rows already counted in `unverified`,
        # so a row whose entry rest is tracked is counted once.
        self._unverified_keys: set[str] = set()
        # P.101 review 14 — set by `_cancel_entry_by_id` / the rest read.
        self._last_cancel_timed_out = False
        self._last_rest_circuit_refused = False
        # P.103 (K1) — set by `_cancel_entry_by_id` when the cancel call
        # failed for a reason other than the order having ended (a timeout,
        # a breaker refusal, an error): each counts toward the breaker.
        self._last_cancel_failed = False
        self._last_cancel_refused_ended = False
        # P.103 (K3) — close orders the verify read as ended with nothing
        # filled (rejected / canceled / expired, 0 filled). A row whose
        # latest close is one of these, and was not re-sent, was not closed
        # by the kill. Order ids are unique, so this is never reset.
        self._close_ended_unfilled: set[str] = set()
        # P.103 (K2) — row keys this press flagged ONLY because the open-order
        # list could not be read (not listed, not tracked by an earlier press).
        self._press_flagged_unlisted: set[str] = set()
        # P.101 review 5 — rows whose bracket legs could not be read as
        # settled (no close sent; unverified) and rows the legs already
        # closed in full (no close needed). Per press.
        self._legs_unsettled: set[str] = set()
        self._legs_closed: set[str] = set()

    @property
    def killed(self) -> bool:
        return self._killed

    def restore_killed_state(self, killed: bool, reason: str | None = None) -> None:
        """P.90 B1 — rehydrate the persisted kill state at boot.

        `engine_state.kill_paused` survived restarts but nothing ever
        read it back into the object, so a killed bot resumed trading
        on its next launch — and the 2h keep-alive task GUARANTEED a
        relaunch, turning every kill into a ≤2h pause. No broker calls
        here: the positions were already flattened when the kill
        engaged; this only restores the entry-blocking state.

        `reason` is the persisted reason, so a re-press after a relaunch or
        mode switch still reports under the kill's own reason.
        """
        self._killed = bool(killed)
        if killed and reason and not self._kill_reason:
            self._kill_reason = str(reason)

    async def _own_book(self) -> list | None:
        """This install's OPEN trade rows FOR THE RUNNING MODE, or None when
        no repo is wired (→ account-wide legacy behavior).

        P.100 P0.3 — scoping is the fix that makes it safe to leave another
        mode's stale rows open: a LIVE kill can no longer see them, so it
        can no longer submit a real-money close for a position the LIVE
        book never owned. When the scope cannot be applied we keep the
        unscoped read — a kill that closes NOTHING is the worse failure —
        but flag it so the operator is told.
        """
        self._own_book_read_failed = False
        self._own_book_unscoped = False
        if self.trades_repo is None:
            return None
        try:
            if self.mode:
                try:
                    return list(await self.trades_repo.list_open(source=self.mode))
                except TypeError as e:
                    # A repo (or test double) without the kwarg. Degrade
                    # loudly rather than fail the kill.
                    self._own_book_unscoped = True
                    log.error(
                        "kill.own_book_unscoped",
                        reason="list_open has no source kwarg",
                        err=str(e),
                        note="the flatten will act on EVERY mode's open rows",
                    )
                    return list(await self.trades_repo.list_open())
            self._own_book_unscoped = True
            log.error(
                "kill.own_book_unscoped",
                reason="no mode wired on the kill switch",
                note="the flatten will act on EVERY mode's open rows",
            )
            return list(await self.trades_repo.list_open())
        except Exception as e:
            # A failed book read must not turn a scoped kill into an
            # account-wide flatten on a SHARED account — treat as an
            # empty own book and let the retry/verify pass warn.
            #
            # P.91 Batch 7 second-pass review — but it must ALSO NOT read as
            # "there was nothing to close". An empty list here made the kill
            # cancel nothing, close nothing, and then report
            # `complete: true, positions_closed: 0, note: null` while every
            # real position was still open at the broker — a false all-clear
            # on the emergency control, during exactly the DB outage that
            # makes the operator most likely to be hitting KILL. The flag
            # below turns the verdict into "unknown" instead.
            log.error("kill.own_book_read_err", err=str(e))
            self._own_book_read_failed = True
            return []

    def _instance_tag(self) -> str:
        try:
            from app.modules.market_data.alpaca_client import _instance_tag

            return _instance_tag()
        except Exception:
            return ""

    async def _cancel_own_orders(self, own_symbols: set[str]) -> int:
        """Cancel the open orders that belong to THIS install.

        P.91 Batch 5 §F — the old rule was "our coid prefix OR any order
        on a symbol we hold". On a SHARED account (and on the operator's
        own account, where they may place manual orders alongside the
        bot) the second half cancelled the operator's resting order
        whenever it happened to be on a symbol the bot also held.

        The obvious narrowing — require a `tra-`/`bot-` coid prefix — is
        UNSAFE and was rejected: Alpaca stamps our client_order_id on the
        bracket PARENT only, and its stop/take-profit children get
        broker-generated UUID coids. Once the parent fills it leaves the
        `status="open"` result set and the working legs come back
        top-level with bare-UUID coids, i.e. indistinguishable from a
        manual order. Skipping them would leave the protective leg
        holding the shares, so the subsequent `close_position(sym, qty)`
        (which, unlike `close_all_positions`, has no cancel-orders
        option) is rejected for insufficient available qty — the kill
        switch would fail to flatten, which is far worse than touching
        one manual order.

        So ownership is established by EVIDENCE, in this order:
          1. the coid carries our own instance prefix (our parents);
          2. the order id is in the executor's `_order_index` (our
             children — the only reliable signal for them);
          3. a legacy TRA coid (`tra-`/`bot-`/`spread-`, i.e. another
             TRA install or a pre-p48.2 one) on a symbol we hold.
        Anything else is left alone and counted, so a skipped order is
        visible rather than silent."""
        orders = await self._snapshot_open_orders()
        if orders is None:
            return 0
        canceled, _timeouts = await self._cancel_ours(orders, own_symbols)
        return canceled

    # P.100 P0.2 — the ownership ladder, extracted verbatim as a PURE
    # function so the restructured (per-symbol) flatten provably applies the
    # same rule the batch pass did. Changing this changes whose orders a
    # kill may cancel; it is pinned by the P.91 Batch 5 §F tests.
    def _ownership_ctx(self) -> tuple[str | None, set[str]]:
        tag = self._instance_tag()
        prefix = f"tra-{tag}-" if tag else None
        own_order_ids: set[str] = set()
        idx = getattr(self.executor, "_order_index", None)
        if isinstance(idx, dict):
            own_order_ids = {str(k) for k in idx}
        return prefix, own_order_ids

    @staticmethod
    def _is_our_order(
        order, own_symbols: set, prefix: str | None, own_order_ids: set[str]
    ) -> bool:
        coid = str(getattr(order, "client_order_id", "") or "")
        sym = getattr(order, "symbol", None)
        oid = str(getattr(order, "id", "") or "")
        return bool(
            (prefix is not None and coid.startswith(prefix))
            or (oid in own_order_ids)
            or (
                sym in own_symbols
                and coid.startswith(("tra-", "bot-", "spread-"))
            )
        )

    @staticmethod
    def _row_key(row) -> str:
        rid = getattr(row, "id", None)
        if rid is not None:
            return f"id:{rid}"
        return f"{getattr(row, 'symbol', None)}:{getattr(row, 'qty', None)}"

    def _circuit_wait_s(self) -> float:
        """P.100 review S01 — seconds until the broker client's REST circuit
        breaker closes again (0 when it is closed or unknown)."""
        until = getattr(self.alpaca, "_cb_open_until", None)
        if isinstance(until, bool) or not isinstance(until, (int, float)):
            return 0.0
        try:
            now = asyncio.get_running_loop().time()
        except RuntimeError:
            return 0.0
        return max(0.0, float(until) - now)

    async def _snapshot_open_orders(self) -> list | None:
        """ONE open-order read for the whole flatten (P.100 P0.2). None on
        failure — the caller keeps flattening; a missed cancel surfaces as
        a refused close, which the last-resort free-and-retry handles."""
        try:
            return list(await self.alpaca.list_orders(status="open", limit=500) or [])
        except Exception as e:
            log.error("kill.list_orders_err", err=str(e))
            return None

    async def _cancel_ours(
        self,
        orders: list,
        own_symbols: set,
        *,
        only_symbol: str | None = None,
        already: set[str] | None = None,
    ) -> tuple[int, int]:
        """Cancel the orders that belong to THIS install, optionally
        restricted to one symbol. Returns (canceled, timeouts)."""
        cancel = getattr(self.alpaca, "cancel_order", None)
        if cancel is None:
            return 0, 0
        prefix, own_order_ids = self._ownership_ctx()
        canceled = 0
        timeouts = 0
        skipped: list[str] = []
        for o in orders or []:
            sym = getattr(o, "symbol", None)
            if only_symbol is not None and sym != only_symbol:
                continue
            oid = str(getattr(o, "id", "") or "")
            if already is not None and oid in already:
                continue
            if not self._is_our_order(o, own_symbols, prefix, own_order_ids):
                if sym in own_symbols:
                    # On a symbol we hold but not attributable to us —
                    # almost certainly the operator's own resting order.
                    skipped.append(f"{sym}:{oid[:8]}")
                continue
            try:
                await cancel(oid)
                canceled += 1
                if already is not None:
                    already.add(oid)
            except BrokerCallTimeout:
                # P.100 P0.1/P0.2 — a cancel that never answered. The leg may
                # or may not be gone; the close that follows will tell us.
                timeouts += 1
                log.error("kill.cancel_timeout", order=oid, symbol=sym)
            except Exception:
                pass
        if skipped:
            log.warning(
                "kill.left_unattributed_orders",
                count=len(skipped),
                orders=skipped[:10],
                note="not stamped by this install and not in its order index "
                     "— left alone (likely operator/manual)",
            )
        return canceled, timeouts

    def _claim_row(self, row) -> bool | None:
        """P.101 review 5 — claim the row's close from the executor. None
        when there is nothing to claim through (no executor support or no
        row id); False when the executor is closing it right now."""
        fn = getattr(self.executor, "try_claim_close", None)
        rid = getattr(row, "id", None)
        if fn is None or rid is None:
            return None
        try:
            return bool(fn(rid))
        except Exception as e:  # noqa: BLE001
            log.warning("kill.claim_err", trade_id=rid, err=str(e))
            return None

    async def _row_still_open(self, row) -> bool | None:
        """P.101 review 6 — re-read a row while its close claim is held.

        The book is read once at the start of a press, and exit management
        keeps running while killed: the executor could close a row between
        that read and this row's turn, drop its guard and release its claim,
        and the kill then sent a second close for it. The executor writes
        CLOSED before it releases the claim, so a read taken after the
        claim cannot miss that close.

        True: still OPEN (or no way to re-read it, or no such row: the book
        listed it moments ago, so flattening stays the safe side); False:
        closed by another path; None: the read failed.

        P.101 review 17 — the re-read row is kept in `_last_reread_row`."""
        self._last_reread_row = None
        rid = getattr(row, "id", None)
        if rid is None:
            return True
        getter = getattr(self.trades_repo, "get", None)
        if getter is None:
            getter = getattr(getattr(self.executor, "trades", None), "get", None)
        if getter is None:
            return True
        try:
            cur = getter(rid)
            if inspect.isawaitable(cur):
                cur = await cur
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("kill.row_reread_err", trade_id=rid, err=str(e))
            return None
        if cur is None:
            return True
        try:
            if int(getattr(cur, "id", rid)) != int(rid):
                return True  # a store that answers one row for every id
        except (TypeError, ValueError):
            return True
        status = getattr(cur, "status", None)
        if not isinstance(status, str):
            return True
        self._last_reread_row = cur
        return status.upper() == "OPEN"

    def _elsewhere_base(self, row) -> int:
        """P.101 review 17 — the qty another path closed for a row the kill
        found closed (measured against the entry's fills). Round 16 used the
        start-of-press book row, whose qty for a PENDING_FILL row is the
        entry's ORDERED qty: shares the entry had bought past what was closed
        were measured against it and dropped. The re-read row the other path
        wrote says what it closed: a CLOSED booked row its qty, any other
        status (an entry stamped never filled) nothing. With no re-read, a
        booked row counts its booked qty and a PENDING_FILL row nothing."""
        cur = self._last_reread_row
        if cur is not None:
            st = str(getattr(cur, "status", "") or "").upper()
            pend = str(getattr(cur, "sm_state", "") or "").upper() == "PENDING_FILL"
            if st == "CLOSED" and not pend:
                try:
                    return int(getattr(cur, "qty", 0) or 0)
                except (TypeError, ValueError):
                    return 0
            return 0
        if str(getattr(row, "sm_state", "") or "").upper() == "PENDING_FILL":
            return 0
        try:
            return int(getattr(row, "qty", 0) or 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _entry_listed(row, orders) -> bool:
        """P.101 review 17 — the row's entry may still be working: it is in
        the open-order snapshot, or the snapshot could not be read."""
        eid = str(getattr(row, "alpaca_order_id", "") or "")
        if not eid:
            return False
        if orders is None:
            return True
        return any(str(getattr(o, "id", "") or "") == eid for o in orders)

    def _closes_to_keep(self, submitted: list) -> set[str]:
        """Close orders a symbol-wide free must not cancel: this flatten's
        own closes and, P.101 review 9, every close the executor holds a
        guard for. The gate refuses a guarded row as a close in flight and
        leaves its close working; freeing the symbol for another row on the
        same name cancelled that close, so the refused row was left with
        nothing working while the result said its close was in flight."""
        keep = {
            oid for kind, oid in self._row_outcomes.values()
            if kind == "submitted" and oid
        } | {oid for _r, oid in submitted if oid}
        meta = getattr(self.executor, "_close_unverified_meta", None)
        if isinstance(meta, dict):
            for entries in list(meta.values()):
                if not isinstance(entries, list):
                    continue
                for e in entries:
                    oid = e.get("order_id") if isinstance(e, dict) else None
                    if oid:
                        keep.add(str(oid))
        return keep

    async def _release_working_legs(
        self, row, sym: str, leg_ids: list, submitted: list
    ) -> int:
        """P.101 review 6 — the row's exit legs are still working (the one
        open-order snapshot failed, a leg cancel timed out, or a leg was
        missing from it). Cancel those legs, else free the symbol's orders
        as the refused-close path does. Before this the row was skipped with
        nothing sent, so the last resort built for legs that hold the shares
        could never run.

        P.101 review 7 — the symbol is also freed when ANY leg cancel did not
        land (timed out, or failed for a reason other than the leg having
        already ended), not only when none did: one leg cancelled and its
        sibling timing out left the row unsettled with nothing sent.

        P.101 review 8 — a leg whose cancel was refused because it had
        already ended (404/422) is not a cancel that failed to land. When
        every leg had ended, `not freed` still freed the symbol, which
        cancelled only unattributed (manual) orders on it: nothing listed
        held the shares any more. The free still runs when no leg id could
        be tried, and a close the broker then refuses gets the refused-close
        free-and-retry."""
        cancel = getattr(self.alpaca, "cancel_order", None)
        entry = str(getattr(row, "alpaca_order_id", "") or "")
        freed = 0
        unsure = 0
        ended = 0
        if cancel is not None:
            for lid in leg_ids:
                lid = str(lid or "")
                if not lid or lid == entry:
                    continue
                try:
                    await cancel(lid)
                    freed += 1
                except BrokerCallTimeout:
                    unsure += 1
                    log.error("kill.leg_cancel_timeout", order=lid, symbol=sym)
                except Exception as e:  # noqa: BLE001
                    # P.101 review 7 — 404/422: the leg already ended and the
                    # recount will see it; anything else may still be working.
                    if _is_order_state_reject(e):
                        ended += 1
                    else:
                        unsure += 1
        # P.101 review 8 — an ended leg counts as released: free the symbol
        # only when a cancel did not land or no leg id could be tried.
        if unsure or not (freed or ended):
            freed += await self._free_symbol_orders(
                sym, skip=self._closes_to_keep(submitted)
            )
        log.warning(
            "kill.working_legs_released_before_close",
            trade_id=getattr(row, "id", None),
            symbol=sym,
            cancelled=freed,
            already_ended=ended,
        )
        return freed

    def _release_row(self, row) -> None:
        fn = getattr(self.executor, "release_close", None)
        rid = getattr(row, "id", None)
        if fn is None or rid is None:
            return
        with contextlib.suppress(Exception):
            fn(rid)

    async def _guard_verdict_for(self, row) -> str | None:
        """The executor's close-guard verdict for a guarded row, or None when
        the row carries no guard (or there is no executor to ask).

        P.101 review 7 — the membership test reads the executor's memory,
        which holds no stored guard until its guard read has succeeded. With
        the boot read and the press's rehydrate read both failed, a row the
        previous process had guarded (a close whose outcome is unknown) looked
        unguarded and was closed again; the verdict's own read never ran.
        Read the stored guards first; while they cannot be read, send nothing
        for the row."""
        self._last_guard_unread = False
        fn = getattr(self.executor, "close_guard_verdict", None)
        guards = getattr(self.executor, "_close_unverified", None)
        rid = getattr(row, "id", None)
        if fn is None or not isinstance(guards, dict) or rid is None:
            return None
        hydrate = getattr(self.executor, "hydrate_guards", None)
        if hydrate is not None:
            try:
                await hydrate()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("kill.guard_read_err", trade_id=rid, err=str(e))
                self._last_guard_unread = True
                return "refuse"
            if getattr(self.executor, "_guards_loaded", True) is False:
                self._last_guard_unread = True
                log.error(
                    "kill.guards_unreadable_not_sent",
                    trade_id=rid,
                    symbol=getattr(row, "symbol", None),
                    note="the stored close guards could not be read - nothing sent for this row",
                )
                return "refuse"
        try:
            if int(rid) not in guards:
                return None
        except (TypeError, ValueError):
            return None
        try:
            return await fn(row)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("kill.close_guard_err", trade_id=rid, err=str(e))
            return "refuse"

    async def _executor_guards_unread(self) -> bool:
        """P.101 review 9 — True when the executor keeps its guards in the
        store (it has a guard key) and they still cannot be read after one
        more attempt. The untracked-order records K3 counts are stored with
        them, so until a read succeeds an empty memory is no evidence that
        the broker holds no order the book cannot see. An executor without
        a guard key (DEMO, no store, a stand-in) is never unread."""
        ex = self.executor
        key_fn = getattr(ex, "_guards_key", None)
        if not callable(key_fn):
            return False
        try:
            if key_fn() is None:
                return False
        except Exception:  # noqa: BLE001 — cannot tell: judge by the read
            pass
        hydrate = getattr(ex, "hydrate_guards", None)
        if hydrate is not None:
            try:
                await hydrate()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("kill.untracked_guard_read_err", err=str(e))
                return True
        return getattr(ex, "_guards_loaded", True) is False

    async def _legs_readable(self, row) -> bool:
        """P.101 review 12 — read the row's bracket legs BEFORE any order
        on its symbol is cancelled. The close path cancelled them first and
        read them after; when that read failed no close went out and the
        position was left with no stop and no target. False only when the
        read itself failed: the caller then cancels nothing and sends
        nothing, so the legs keep protecting the position."""
        legs_fn = getattr(self.executor, "settled_exit_legs", None)
        if legs_fn is None or not getattr(row, "alpaca_order_id", None):
            return True
        why: dict = {}
        try:
            try:
                res = await legs_fn(row, wait=False, why=why)
            except TypeError:
                return True  # an executor that cannot pre-read
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning(
                "kill.exit_legs_preread_err",
                symbol=getattr(row, "symbol", None),
                err=str(e),
            )
            return False
        return not (res is None and why.get("reason") == "read_error")

    async def _residual_qty(self, row, why: dict | None = None) -> int | None:
        """P.101 review 5 — what the row still holds at the broker: its qty
        less what its bracket legs already sold, once no leg can sell more.
        None when that cannot be known. A row whose legs cannot be asked about
        (no executor support, no entry order id) keeps its qty."""
        qty = int(getattr(row, "qty", 0) or 0)
        legs_fn = getattr(self.executor, "settled_exit_legs", None)
        if legs_fn is None or not getattr(row, "alpaca_order_id", None):
            return qty
        try:
            if why is not None:
                try:
                    legs = await legs_fn(row, why=why)
                except TypeError:
                    legs = await legs_fn(row)
            else:
                legs = await legs_fn(row)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("kill.exit_legs_err", symbol=getattr(row, "symbol", None), err=str(e))
            return None
        if legs is None:
            return None
        try:
            return qty - int(legs[0] or 0)
        except (TypeError, ValueError, IndexError):
            return None

    def _settle_residual(self, row, left: int | None) -> bool:
        """Record a row the close must not be sent for. True when no close
        should go out."""
        key = self._row_key(row)
        if left is None or left < 0:
            self._legs_unsettled.add(key)
            self._row_outcomes[key] = ("unsettled", None)
            log.error(
                "kill.close_not_sent_legs_unsettled",
                trade_id=getattr(row, "id", None),
                symbol=getattr(row, "symbol", None),
                left=left,
                note="the bracket legs could not be counted - nothing sent for this row",
            )
            return True
        self._legs_unsettled.discard(key)
        if left == 0:
            self._legs_closed.add(key)
            self._row_outcomes[key] = ("legs", None)
            # P.101 review 16 — the legs sold the qty the row was closed from.
            self._row_close_base[key] = int(getattr(row, "qty", 0) or 0)
            log.warning(
                "kill.row_already_closed_by_its_legs",
                trade_id=getattr(row, "id", None),
                symbol=getattr(row, "symbol", None),
            )
            return True
        return False

    async def _close_own_positions(
        self, own_rows: list
    ) -> tuple[int, list[tuple[object, str | None]], int]:
        """Close each own OPEN row's qty per symbol (never the whole
        symbol position — another install may hold the same name).

        Returns (submitted_count, [(row, close_order_id | None)],
        timeout_count). The order ids drive the P.90 order-status verify; a
        None id means the submission itself FAILED (that row is retried).

        P.100 P0.2 — a row whose close TIMED OUT appears in neither list.
        It is reported separately and never retried: the call may well have
        reached the broker, and re-closing a position that did close would
        open a short."""
        closed = 0
        timeouts = 0
        submitted: list[tuple[object, str | None]] = []
        self._last_close_circuit_refused = False

        def _note(row, kind: str, oid: str | None = None, qty: int | None = None) -> None:
            self._row_outcomes[self._row_key(row)] = (kind, oid)
            if kind in ("submitted", "timeout"):
                # P.101 review 16 — what this close covers: the qty it was
                # sized from (the row's, or what had filled for a
                # PENDING_FILL row), less what the legs sold.
                self._row_close_base[self._row_key(row)] = int(
                    getattr(row, "qty", 0) or 0
                )
            if kind == "timeout":
                # P.101 review 14 — counted in `timeouts` (once per row).
                self._unverified_keys.add(self._row_key(row))
            if kind in ("submitted", "timeout"):
                # P.100 verification K1 — the executor's own sweeps (max-hold,
                # EOD) keep running while killed; they must see this close.
                # P.101 review 5 — with the qty it was sent for and its id.
                _in_flight = getattr(self.executor, "note_close_in_flight", None)
                _rid = getattr(row, "id", None)
                if _in_flight is not None and _rid is not None:
                    try:
                        try:
                            _in_flight(
                                _rid, qty=qty, order_id=oid,
                                symbol=getattr(row, "symbol", None),
                            )
                        except TypeError:
                            try:
                                _in_flight(_rid, qty=qty, order_id=oid)
                            except TypeError:
                                _in_flight(_rid)
                    except Exception:  # noqa: BLE001
                        pass

        for row in own_rows:
            sym = getattr(row, "symbol", None)
            qty = int(getattr(row, "qty", 0) or 0)
            if not sym or qty <= 0:
                continue
            # P.101 review 5 — close only what the bracket legs left.
            _why: dict = {}
            left = await self._residual_qty(row, why=_why)
            if left is None and _why.get("reason") == "working":
                # P.101 review 6 — the legs can still fill: release them and
                # count again. A leg read that FAILED sends nothing (fills
                # unknown).
                await self._release_working_legs(
                    row, sym, list(_why.get("working_ids") or []), submitted
                )
                left = await self._residual_qty(row)
            if self._settle_residual(row, left):
                continue
            qty = int(left or qty)
            try:
                ref = await self.alpaca.close_position(sym, qty=qty)
                closed += 1
                oid = str(getattr(ref, "id", "") or "") or None
                submitted.append((row, oid))
                _note(row, "submitted" if oid else "failed", oid, qty)
                continue
            except BrokerCallTimeout as e:
                timeouts += 1
                _note(row, "timeout", None, qty)
                log.error("kill.close_timeout", symbol=sym, qty=qty, err=str(e))
                continue
            except AlpacaCircuitOpen as e:
                # P.100 review S01 — the breaker refused the call; nothing
                # was sent. Freeing the symbol's orders would be refused too,
                # so hand the row back and let the caller wait for the
                # cooldown instead of burning it in milliseconds.
                self._last_close_circuit_refused = True
                _note(row, "failed")
                submitted.append((row, None))
                log.error("kill.close_circuit_open", symbol=sym, err=str(e))
                continue
            except Exception as e:
                log.error("kill.close_own_err", symbol=sym, err=str(e))
            # P.91 Batch 5 review — LAST RESORT. The close was refused; the
            # overwhelmingly common cause is a resting order still holding
            # the shares (`close_position`, unlike `close_all_positions`,
            # has no cancel-orders option). Cancel EVERY remaining open
            # order on this symbol — including ones we could not attribute
            # to ourselves — and retry once.
            #
            # This deliberately may cancel an operator's manual resting
            # order, and only ever on a symbol we are actively flattening
            # during a kill. Failing to flatten during a kill is strictly
            # worse than cancelling one manual order, and the alternative
            # is silently leaving a real position open. Every such cancel
            # is logged so the operator can see exactly what was touched.
            freed = await self._free_symbol_orders(
                sym, skip=self._closes_to_keep(submitted)
            )
            if not freed:
                submitted.append((row, None))
                _note(row, "failed")
                continue
            # P.101 review 5 — freeing the symbol cancelled the legs too:
            # count what they sold before the retry.
            left = await self._residual_qty(row)
            if self._settle_residual(row, left):
                continue
            qty = int(left or qty)
            try:
                ref = await self.alpaca.close_position(sym, qty=qty)
                closed += 1
                oid = str(getattr(ref, "id", "") or "") or None
                submitted.append((row, oid))
                _note(row, "submitted" if oid else "failed", oid, qty)
            except BrokerCallTimeout as e:
                timeouts += 1
                _note(row, "timeout", None, qty)
                log.error(
                    "kill.close_retry_timeout", symbol=sym, qty=qty, err=str(e)
                )
            except Exception as e:  # noqa: BLE001
                if isinstance(e, AlpacaCircuitOpen):
                    self._last_close_circuit_refused = True
                log.error("kill.close_own_retry_err", symbol=sym, err=str(e))
                submitted.append((row, None))
                _note(row, "failed")
        return closed, submitted, timeouts

    async def _free_symbol_orders(self, symbol: str, skip: set[str] | None = None) -> int:
        """Cancel every remaining OPEN order on `symbol` so a refused
        flatten can proceed. Returns how many were cancelled (0 means
        nothing was holding the shares, so the refusal has another
        cause and a retry would be pointless)."""
        cancel = getattr(self.alpaca, "cancel_order", None)
        if cancel is None:
            return 0
        try:
            orders = await self.alpaca.list_orders(status="open", limit=500)
        except Exception as e:  # noqa: BLE001
            log.error("kill.free_symbol_list_err", symbol=symbol, err=str(e))
            return 0
        freed = 0
        for o in orders or []:
            if getattr(o, "symbol", None) != symbol:
                continue
            oid = str(getattr(o, "id", "") or "")
            if not oid:
                continue
            if skip and oid in skip:
                # This flatten's own close for another row, or (P.101 review
                # 9) a close the executor holds a guard for: cancelling it
                # would strand that row with nothing working.
                continue
            try:
                await cancel(oid)
                freed += 1
            except Exception:  # noqa: BLE001
                pass
        if freed:
            log.warning(
                "kill.freed_symbol_orders",
                symbol=symbol,
                count=freed,
                note=(
                    "flatten was refused — cancelled every open order on "
                    "this symbol (possibly including a manual one) so the "
                    "kill could close the position"
                ),
            )
        return freed

    async def _persist_kill_state(self, reason: str) -> bool:
        """Write the engaged kill to engine_state. P.100 P0.2 — called
        BEFORE the flatten so a hung broker can never leave a restart-proof
        kill unrecorded. Returns True when the kill reached the store."""
        if self.engine_state_repo is None:
            return False
        now = datetime.now(UTC).isoformat()
        row = {
            "killed": True,
            "reason": reason,
            "ts": now,
            # P.100 review S04 — the row is one key shared by every mode.
            # Stamping the mode is what lets a LIVE kill survive an operator
            # pressing Start in DEMO or PAPER.
            "mode": self.mode,
        }
        if self.mode and self.mode != "LIVE":
            # P.100 verification V08/V22 — a DEMO or PAPER kill must never
            # REPLACE an engaged LIVE kill: pressing Start in that mode would
            # then write an unkilled row, and switching back to LIVE would
            # find real-money trading un-killed. The LIVE row is kept and this
            # mode's kill rides along under `other_modes`.
            try:
                existing = await self.engine_state_repo.get("kill_paused")
            except Exception as e:  # noqa: BLE001
                log.warning("kill.persist_preserved_row_unreadable", mode=self.mode, err=str(e))
                return False
            _stamped = (
                str(existing.get("mode") or "").upper()
                if isinstance(existing, dict) else ""
            )
            if (
                isinstance(existing, dict)
                and existing.get("killed")
                and _stamped
                and _stamped != str(self.mode).upper()
            ):
                other = dict(existing.get("other_modes") or {})
                other[self.mode] = {"killed": True, "reason": reason, "ts": now}
                row = {**existing, "other_modes": other}
                log.warning(
                    "kill.persist_preserved_live_kill"
                    if _stamped == "LIVE"
                    else "kill.persist_preserved_other_mode_kill",
                    mode=self.mode,
                    stamped=_stamped,
                )
            elif (
                isinstance(existing, dict)
                and existing.get("killed")
                and _stamped == str(self.mode).upper()
            ):
                # P.101 review 20 — this mode's own killed row (its switch was
                # un-killed in memory while the row kept its stamp: a Start
                # whose write failed, a restore whose read failed): the other
                # modes' kills riding on it are kept. Round 19 wrote a fresh
                # row and dropped them.
                _om = existing.get("other_modes")
                _others = {
                    str(k): v
                    for k, v in (_om.items() if isinstance(_om, dict) else ())
                    if str(k).upper() != str(self.mode).upper()
                }
                if _others:
                    row["other_modes"] = _others
                    log.warning(
                        "kill.persist_kept_other_mode_kills",
                        mode=self.mode,
                        kept=sorted(_others),
                    )
        elif self.mode == "LIVE":
            # P.101 review M3 — the mirror case: a LIVE kill written over an
            # engaged DEMO/PAPER kill (a PAPER kill carried into LIVE on a mode
            # switch, or a LIVE engage while PAPER is killed) replaced that row,
            # so lifting LIVE later left PAPER un-killed though nobody lifted it
            # in PAPER. The other mode's kill now rides along under
            # `other_modes`. A read failure never blocks writing a LIVE kill.
            try:
                existing = await self.engine_state_repo.get("kill_paused")
            except Exception as e:  # noqa: BLE001
                log.warning("kill.persist_live_existing_unreadable", err=str(e))
                existing = None
            if isinstance(existing, dict):
                other = {
                    str(k): v for k, v in dict(existing.get("other_modes") or {}).items()
                    if str(k).upper() != "LIVE"
                }
                stamped = str(existing.get("mode") or "").upper()
                if existing.get("killed") and stamped and stamped != "LIVE":
                    other[stamped] = {
                        "killed": True,
                        "reason": existing.get("reason"),
                        "ts": existing.get("ts"),
                    }
                if other:
                    row["other_modes"] = other
        try:
            await self.engine_state_repo.set("kill_paused", row)
            return True
        except Exception as e:
            log.warning("kill.persist_err", err=str(e))
            return False

    async def _ensure_kill_persisted(self, reason: str) -> None:
        """P.100 verification V12 — a re-press after the first write failed
        writes the kill now, unless a killed row for this mode is already
        there (a restored switch). Keeps the ORIGINAL reason."""
        if self._kill_persisted or self.engine_state_repo is None:
            return
        try:
            existing = await self.engine_state_repo.get("kill_paused")
        except Exception as e:  # noqa: BLE001
            log.warning("kill.repersist_read_err", err=str(e))
            return
        if isinstance(existing, dict) and existing.get("killed"):
            stamped = str(existing.get("mode") or "").upper()
            others = existing.get("other_modes") or {}
            if not stamped or stamped == str(self.mode or "").upper() or (
                self.mode and self.mode in others
            ):
                self._kill_persisted = True
                return
        self._kill_persisted = await self._persist_kill_state(
            self._kill_reason or reason
        )
        if self._kill_persisted:
            log.warning("kill.repersisted_after_failed_write", mode=self.mode)

    async def _settle_pending_entry(self, row, already: set) -> tuple[str, int]:
        """P.100 verification K2 — a PENDING_FILL row has no confirmed
        position. Sending `close_position(row.qty)` for it sold shares the
        bot never bought (the operator's own, on a real account) and, when
        refused, the free-every-order last resort cancelled the operator's
        manual orders. Settle it on broker evidence instead:
        ("done", 0) no fill and the entry is dead; ("close", n) n shares
        filled and must be closed; ("unverified", 0) the broker could not
        tell us."""
        self._last_settle_circuit_refused = False
        self._last_settle_still_working = False
        self._last_settle_unfilled_working = False
        get_order = getattr(self.alpaca, "get_order", None)
        cancel = getattr(self.alpaca, "cancel_order", None)
        oid = str(getattr(row, "alpaca_order_id", "") or "")
        if get_order is None or not oid:
            return ("unverified", 0)

        def _filled(o) -> int:
            try:
                return int(float(getattr(o, "filled_qty", 0) or 0))
            except (TypeError, ValueError):
                return 0

        try:
            order = await get_order(oid)
        except Exception as e:  # noqa: BLE001
            log.error("kill.pending_entry_read_err", order=oid, err=str(e))
            if isinstance(e, AlpacaCircuitOpen):
                self._last_settle_circuit_refused = True
            # P.101 review 10 — still cancel it by its own id. With the
            # open-order snapshot failed too, nothing else cancels it, and a
            # working GTC entry could fill after the kill. Cancelling this
            # install's own entry is always safe here (an order that already
            # ended answers 404/422); whatever filled stays unverified.
            if cancel is not None and oid not in already:
                try:
                    await cancel(oid)
                    already.add(oid)
                    self._settle_cancels += 1
                except asyncio.CancelledError:
                    raise
                except Exception as ce:  # noqa: BLE001
                    if isinstance(ce, AlpacaCircuitOpen):
                        self._last_settle_circuit_refused = True
                    log.warning(
                        "kill.pending_entry_blind_cancel_err", order=oid, err=str(ce)
                    )
            return ("unverified", 0)
        status = str(getattr(order, "status", "") or "").lower()
        if status not in ("filled", "closed") and status not in _TERMINAL_NO_FILL:
            if cancel is not None and oid not in already:
                try:
                    await cancel(oid)
                    already.add(oid)
                    self._settle_cancels += 1
                except BrokerCallTimeout:
                    return ("unverified", 0)
                except Exception as ce:  # noqa: BLE001 — an order-state reject is fine
                    if isinstance(ce, AlpacaCircuitOpen):
                        self._last_settle_circuit_refused = True
            try:
                order = await get_order(oid)
            except Exception as e:  # noqa: BLE001
                log.error("kill.pending_entry_reread_err", order=oid, err=str(e))
                if isinstance(e, AlpacaCircuitOpen):
                    self._last_settle_circuit_refused = True
                return ("unverified", 0)
            status = str(getattr(order, "status", "") or "").lower()
        qty = _filled(order)
        if qty > 0:
            # P.101 review 12 — a partly filled entry whose cancel did not
            # land: the filled part is closed, but the rest is still working
            # and can fill after the kill, so the kill is not reported clean.
            if status not in ("filled", "closed") and status not in _TERMINAL_NO_FILL:
                self._last_settle_still_working = True
            return ("close", qty)
        if status in _TERMINAL_NO_FILL:
            stamp = getattr(self.executor, "_cancel_pending_entry", None)
            if stamp is not None:
                try:
                    await stamp(int(getattr(row, "id", 0) or 0), row)
                except Exception as e:  # noqa: BLE001
                    log.warning("kill.pending_entry_stamp_err", order=oid, err=str(e))
            return ("done", 0)
        # P.101 review 17 — read fine: still working, nothing filled, and the
        # cancel did not end it. Only an entry order that may still fill (no
        # position), reported as such rather than as an unconfirmed close.
        self._last_settle_unfilled_working = True
        return ("unverified", 0)

    async def _settle_pending_after_breaker(
        self, row, already: set, deadline: float
    ) -> tuple[str, int, bool]:
        """P.101 review 11 — settle a PENDING_FILL row, waiting out the
        broker's circuit breaker once when it refused the read or the
        cancel. The outage that fails the reads before the row loop opens
        the breaker, and the settle was refused locally in milliseconds:
        the entry kept working and could fill after the kill. A close row
        in that state already waits out the cooldown inside the budget.
        Returns (kind, filled_qty, still_refused_by_the_breaker).
        `_settle_cancels` counts the cancels both attempts landed."""
        self._settle_cancels = 0
        kind, fq = await self._settle_pending_entry(row, already)
        if kind != "unverified" or not self._last_settle_circuit_refused:
            return kind, fq, False
        wait = self._circuit_wait_s()
        loop = asyncio.get_running_loop()
        if loop.time() + wait < deadline:
            log.warning(
                "kill.pending_entry_waiting_for_breaker",
                trade_id=getattr(row, "id", None),
                wait_s=round(wait, 2),
            )
            if wait > 0:
                await asyncio.sleep(wait + 0.05)
            kind, fq = await self._settle_pending_entry(row, already)
            if kind != "unverified" or not self._last_settle_circuit_refused:
                return kind, fq, False
        return kind, fq, True

    async def _cancel_entry_by_id(self, row, already: set) -> int:
        """P.101 review 13 — cancel this row's own entry order by its id
        (never a leg). 1 when the cancel landed, else 0. An accepted
        cancel is not an ended order (see `_read_entry_rest`).

        P.101 review 14 — a timed-out cancel sets `_last_cancel_timed_out`
        and a breaker refusal `_last_rest_circuit_refused`.

        P.101 review 20 — a cancel the broker refused because the order had
        already ended (404/422) sets `_last_cancel_refused_ended` and is
        logged as a refusal (the read after it says what it filled)."""
        self._last_cancel_timed_out = False
        self._last_cancel_refused_ended = False
        self._last_cancel_failed = False
        cancel = getattr(self.alpaca, "cancel_order", None)
        oid = str(getattr(row, "alpaca_order_id", "") or "")
        if cancel is None or not oid or oid in already:
            return 0
        try:
            await cancel(oid)
        except asyncio.CancelledError:
            raise
        except BrokerCallTimeout as e:
            self._last_cancel_timed_out = True
            self._last_cancel_failed = True
            log.error("kill.entry_cancel_by_id_timeout", order=oid, err=str(e))
            return 0
        except Exception as e:  # noqa: BLE001
            if isinstance(e, AlpacaCircuitOpen):
                self._last_rest_circuit_refused = True
            if _is_order_state_reject(e):
                self._last_cancel_refused_ended = True
                log.warning("kill.entry_cancel_by_id_refused", order=oid, err=str(e))
            else:
                self._last_cancel_failed = True
                log.warning("kill.entry_cancel_by_id_err", order=oid, err=str(e))
            return 0
        already.add(oid)
        return 1

    def _track_booked_entry(self, row, orders) -> str | None:
        """P.101 review 15/16/20 — a booked row's entry that may still be
        working (listed at the snapshot, the snapshot unreadable, or tracked
        by an earlier press) is tracked at the booked qty; its key, else
        None (a PENDING_FILL row, whose settle handles its entry, or a row
        with no entry id).

        Round 20: also used for a row held back (a close in flight
        elsewhere, a failed re-read, unreadable guards) or not reached before
        the budget ran out. Round 19 tracked only a row whose close was
        sent, and a held-back row's working entry was never cancelled,
        tracked or reported."""
        if str(getattr(row, "sm_state", "") or "").upper() == "PENDING_FILL":
            return None
        eid = str(getattr(row, "alpaca_order_id", "") or "")
        if not eid:
            return None
        key = self._row_key(row)
        _earlier = key in self._entry_rest_working
        if (
            orders is None
            or any(str(getattr(o, "id", "") or "") == eid for o in orders)
            or _earlier
        ):
            if orders is None and not _earlier:
                # P.103 (K2) — flagged only because the list could not be
                # read: if the list read again shows the entry is not open,
                # it is not cancelled (see engage).
                self._press_flagged_unlisted.add(key)
            self._track_rest(key, row, int(getattr(row, "qty", 0) or 0))
            return key
        return None

    def _flag_unlisted(self, key: str, orders) -> None:
        """P.103 round 22 (R2) — the entry of a row found closed during the
        press (closed elsewhere, or its close finished) is flagged for a
        cancel when the open-order list could not be read; like an entry
        `_track_booked_entry` flags, it is then checked against the list read
        again before the cancels. Round 21 checked only those, so these
        entries were still cancelled by id (each refused, using up the
        grace before the sweep reached an orphan entry)."""
        if orders is None and key not in self._entry_rest_working:
            self._press_flagged_unlisted.add(key)

    def _track_rest(self, key: str, row, filled_qty: int) -> None:
        """P.101 review 14 — a partly filled entry whose rest is still
        working, with the filled qty its settle saw."""
        self._entry_rest_working[key] = row
        self._note_rest_seen(key, row, filled_qty)

    def _note_rest_seen(self, key: str, row, filled_qty: int | None) -> None:
        """P.101 review 16 — the most this row's entry is known to have
        filled (a filled qty never goes down), and the row."""
        if filled_qty is not None:
            self._entry_rest_seen[key] = max(
                int(self._entry_rest_seen.get(key, 0) or 0), int(filled_qty or 0)
            )
        self._rest_rows[key] = row

    def _untrack_rest(self, key: str) -> None:
        """The rest ended: no longer tracked as working. What the entry
        filled stays on record (P.101 review 16)."""
        self._entry_rest_working.pop(key, None)

    def _forget_rest(self, key: str) -> None:
        """P.101 review 16 — the entry ended with nothing filled."""
        self._entry_rest_working.pop(key, None)
        self._entry_rest_seen.pop(key, None)
        self._entry_rest_filled.pop(key, None)
        self._row_close_base.pop(key, None)
        self._entry_unread.pop(key, None)
        self._elsewhere_extra.pop(key, None)

    def _note_entry_read(self, key: str, row, state: str) -> None:
        """P.101 review 17 — a read of a closed row's entry that failed
        leaves its fills unknown: counted (not confirmed) and re-read by a
        re-press. Round 16 dropped a failed read, and the kill read complete
        while shares the entry filled past the close could be held.

        P.101 review 18 — marked whether or not the entry is also tracked as
        working (the tally counts it once): an entry whose latest read failed
        is never 'only an entry order that may still fill', since it may have
        filled past the close. Nothing is marked when the broker offers no
        order read at all (DEMO): there is no read to make."""
        if getattr(self.alpaca, "get_order", None) is None:
            return
        if state == "unknown":
            if key not in self._entry_unread:
                # P.101 review 19 — a trade whose close did not go out (its
                # legs could not be read) is not 'a closed trade'.
                log.error(
                    "kill.entry_fills_unread",
                    order=str(getattr(row, "alpaca_order_id", "") or ""),
                    symbol=getattr(row, "symbol", None),
                    note=(
                        "the entry order of a closed trade could not be read, "
                        "so shares it filled past what was closed are unknown"
                        if self._row_closed_by_kill(key)
                        else "the entry order of a trade the kill did not close "
                        "could not be read, so what it filled is unknown"
                    ),
                )
            self._entry_unread[key] = row
        else:
            self._entry_unread.pop(key, None)

    def _settle_follow(
        self, key: str, row, state: str, filled: int | None, may_work: bool
    ) -> None:
        """P.101 review 18 — record a follow-up read of a closed row's entry.
        An entry the kill had reason to think may still be working (listed
        open, or the open-order list unreadable) that it could not confirm
        ended is tracked as working, so the note says it may still fill and
        a re-press cancels it by id. Round 17 only marked it unread, and the
        note sent the operator to positions but not to open orders."""
        self._apply_rest_state(key, row, state, filled)
        if (
            may_work and state == "unknown"
            and getattr(self.alpaca, "get_order", None) is not None
        ):
            self._entry_rest_working[key] = row
        self._note_entry_read(key, row, state)

    @staticmethod
    def _residual_verdict(state: str, filled: int | None) -> str | None:
        """P.101 review 17 — what a read of a residual entry (one of no open
        trade) after the kill's cancel attempt says: "filled" when it filled
        anything (a position no trade holds), "working" when it still works
        with nothing filled, "unread" when it could not be read, None when it
        ended with nothing filled.

        P.101 review 18 — "partial" when it filled some AND still works: its
        rest may still fill too (reported with the partly filled orders the
        kill leaves working). Round 17 called it filled before the cancel."""
        # P.101 review 19 — "unknown" with fills: a read showed it still
        # working with those fills and the next read failed (a read that
        # showed it ended returns "ended"), so its rest may still fill.
        if (filled or 0) > 0:
            return "partial" if state in ("working", "unknown") else "filled"
        if state == "working":
            return "working"
        if state == "unknown":
            return "unread"
        return None

    def _untracked_symbols_now(self) -> set[str]:
        """P.101 review 16 — symbols the executor's untracked-order records
        report (each counted in `unverified` by symbol)."""
        _untracked = getattr(self.executor, "untracked_symbols", None)
        if not callable(_untracked):
            return set()
        try:
            return {str(s) for s in _untracked()}
        except Exception:  # noqa: BLE001
            return set()

    async def _read_entry_rest(
        self, row, *, poll: bool, deadline: float | None = None
    ) -> tuple[str, int | None]:
        """P.101 review 14 — read a partly filled entry whose rest was
        still working. An accepted cancel does not end it: Alpaca answers
        the cancel before the order leaves pending_cancel, and a
        pending_cancel order can still fill. Round 13 took a landed cancel
        as the end of the rest, so a kill whose own re-read had just shown
        the entry still working reported complete, and a re-press cleared
        the entry without reading it.

        Returns (state, filled): state "ended" (canceled, expired,
        rejected or filled), "working", or "unknown" (the read failed);
        filled is what the entry has filled in all, from the last read
        that succeeded (None when none did). With `poll`, a working read is
        re-read briefly (KILL_REST_CONFIRM_READS), never past `deadline`.

        P.101 review 16 — the filled qty, not the shares past a settled
        qty: what the kill left unclosed is derived once per press
        (`_derive_rest_filled`), against the close that actually went out."""
        get_order = getattr(self.alpaca, "get_order", None)
        oid = str(getattr(row, "alpaca_order_id", "") or "")
        if get_order is None or not oid:
            return ("unknown", None)
        loop = asyncio.get_running_loop()
        reads = max(1, int(KILL_REST_CONFIRM_READS)) if poll else 1
        state: str = "unknown"
        filled: int | None = None
        for n in range(reads):
            if n:
                if deadline is not None and (
                    loop.time() + KILL_REST_CONFIRM_POLL_S >= deadline
                ):
                    break
                await asyncio.sleep(KILL_REST_CONFIRM_POLL_S)
            try:
                order = await get_order(oid)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                if isinstance(e, AlpacaCircuitOpen):
                    self._last_rest_circuit_refused = True
                log.warning("kill.entry_rest_read_err", order=oid, err=str(e))
                return ("unknown", filled)
            status = str(getattr(order, "status", "") or "").lower()
            try:
                filled = int(float(getattr(order, "filled_qty", 0) or 0))
            except (TypeError, ValueError):
                filled = 0
            if status in ("filled", "closed") or status in _TERMINAL_NO_FILL:
                return ("ended", filled)
            state = "working"
        return (state, filled)

    def _apply_rest_state(
        self, key: str, row, state: str, filled: int | None
    ) -> None:
        """P.101 review 14 — act on `_read_entry_rest`: the rest ends only
        on a read that shows the entry ended.

        P.101 review 16 — records what the entry filled; the shares the kill
        left unclosed are derived after the verify (`_derive_rest_filled`).
        Round 15 decided here, and folded shares into a row whose close had
        not gone out: the same press's verify retry then re-sent that close
        at the pre-fold qty, and the shares were lost from the report. An
        entry that reads still working is tracked (a re-press re-checks
        it)."""
        self._note_rest_seen(key, row, filled)
        if state == "ended":
            self._untrack_rest(key)
        elif state == "working":
            self._entry_rest_working[key] = row

    def _row_closed_by_kill(self, key: str) -> bool:
        """P.101 review 15 — True when this kill sent the row's close, or
        the row was otherwise closed (its legs, another path): shares its
        entry filled past what that covered were left out of it. False when
        no close is out (legs unsettled, a failed close, not reached).

        P.103 (K3) — also False when the row's latest close was accepted and
        then ended with nothing filled (the verify read it rejected, canceled
        or expired) and was not re-sent: it closed nothing, so the entry's
        fills are not "past what was closed". A re-sent close has a new id."""
        prior = self._row_outcomes.get(key)
        if prior is None:
            return False
        if prior[0] == "submitted" and prior[1] and prior[1] in self._close_ended_unfilled:
            return False
        return prior[0] in (
            "submitted", "timeout", "legs", "closed_elsewhere",
        )

    def _derive_rest_filled(self) -> None:
        """P.101 review 16 — once per press, after the verify: shares a
        row's entry filled past the qty the kill's close for the row covered
        (`_row_close_base`) are shares the kill did not close (reported,
        never sold here). Round 15 decided this at each read and folded the
        shares into a row whose close had not gone out yet: the same press's
        verify retry then re-sent that close at the pre-fold qty, and the
        shares were lost from the report (the kill read complete). A row
        with no close out (a failed close, legs that could not be counted, a
        row not reached or held back) is unconfirmed as a whole, so its
        shares are not singled out; a later press that closes it measures
        them against that close.

        P.101 review 18 — a trade closed outside the kill ('closed_elsewhere')
        is measured the same way, but its shares go to `_elsewhere_extra`: the
        other path's close (a bracket leg covers the whole entry) may have
        sold them, so they may still be held, not 'not closed by the kill'."""
        for key, seen in list(self._entry_rest_seen.items()):
            base = self._row_close_base.get(key)
            if base is None or not self._row_closed_by_kill(key):
                self._entry_rest_filled.pop(key, None)
                self._elsewhere_extra.pop(key, None)
                continue
            extra = max(0, int(seen or 0) - int(base))
            if extra <= 0:
                self._entry_rest_filled.pop(key, None)
                self._elsewhere_extra.pop(key, None)
                continue
            _prior = self._row_outcomes.get(key)
            if _prior is not None and _prior[0] == "closed_elsewhere":
                self._entry_rest_filled.pop(key, None)
                if self._elsewhere_extra.get(key) != extra:
                    _r = self._rest_rows.get(key)
                    log.error(
                        "kill.entry_fills_past_trade_closed_elsewhere",
                        order=str(getattr(_r, "alpaca_order_id", "") or ""),
                        symbol=getattr(_r, "symbol", None),
                        filled=int(seen),
                        trade_qty=int(base),
                        beyond=extra,
                        note=(
                            "the trade was closed outside the kill; shares its "
                            "entry filled beyond the trade may still be held"
                        ),
                    )
                self._elsewhere_extra[key] = extra
                continue
            self._elsewhere_extra.pop(key, None)
            if self._entry_rest_filled.get(key) != extra:
                _r = self._rest_rows.get(key)
                log.error(
                    "kill.entry_rest_filled_after_close",
                    order=str(getattr(_r, "alpaca_order_id", "") or ""),
                    symbol=getattr(_r, "symbol", None),
                    filled=int(seen),
                    close_covered=int(base),
                    filled_since=extra,
                    note=(
                        "the entry filled more than was closed for its trade; "
                        "the kill did not close those shares"
                    ),
                )
            self._entry_rest_filled[key] = extra

    async def _audit_incomplete(self, reason: str, result: dict) -> None:
        if self.audit_logger is None or not kill_result_incomplete(result):
            return
        r = str(reason or "").lower()
        user = (
            "operator" if "operator" in r
            else "throttle" if "drawdown" in r
            else "breaker" if "daily_loss" in r
            else "system"
        )
        try:
            await self.audit_logger.record(
                action="KILL_SWITCH_INCOMPLETE",
                user=user,
                payload={"reason": reason, **result},
            )
            result["incomplete_audited"] = True
        except Exception as e:  # noqa: BLE001
            log.warning("kill.incomplete_audit_err", err=str(e))

    async def engage(
        self, *, reason: str = "MANUAL", retry_incomplete: bool = False
    ) -> dict[str, int]:
        """Engage the kill switch. Returns counts for telemetry.

        Re-engage when already killed: returns immediately with zeros —
        unless `retry_incomplete` (an OPERATOR re-press), which re-attempts
        the flatten from the last attempt's per-row record: a close that
        timed out is never re-sent, a submitted close is verified rather
        than duplicated, and only rows whose close provably did not go out
        are tried again. A press while a flatten is still RUNNING returns
        `in_progress` instead.
        """
        async with self._lock:
            if self._engaging:
                # P.100 review (unverified U2) — a second press while the
                # first flatten is still running. Its zeros say nothing about
                # the outcome, and the running flatten reports for itself.
                log.info("kill.flatten_in_progress")
                return {
                    "already_engaged": True,
                    "in_progress": True,
                    # P.101 review 6 — the running flatten may be the
                    # breaker's or the throttle's, not an earlier press.
                    # P.101 review 7 — and a running re-press flatten is the
                    # operator's, whatever reason the kill was engaged for.
                    "engaged_by": self._flatten_reason or self._kill_reason,
                    "orders_canceled": 0,
                    "positions_closed": 0,
                    "retries": 0,
                    "own_rows": 0,
                }
            if self._killed and not retry_incomplete:
                log.info("kill.already_engaged")
                return {
                    # P.91 Batch 7 second-pass review — a re-press did NOT
                    # re-attempt the flatten, so these zeros mean "nothing
                    # done now", not "nothing left to do". Without the flag
                    # the endpoint upgraded that to `complete: true` and
                    # dropped the "check OPEN POSITIONS" caveat — turning a
                    # second press into a false all-clear.
                    "already_engaged": True,
                    "orders_canceled": 0,
                    "positions_closed": 0,
                    "retries": 0,
                    # P.91 Batch 5 review — callers need to distinguish
                    # "nothing to do" from "had positions, closed none".
                    "own_rows": 0,
                }
            retrying = bool(self._killed)
            if not retrying:
                self._row_outcomes = {}
                self._entry_rest_working = {}
                self._entry_rest_seen = {}
                self._rest_rows = {}
                self._row_close_base = {}
                self._entry_rest_filled = {}
                self._row_close_rows = {}
                self._entry_unread = {}
                self._elsewhere_extra = {}
                self._legacy_close_all_timed_out = False
                self._kill_reason = reason
                self._kill_persisted = False
            # P.101 review 7 — who started THIS flatten; `_kill_reason`
            # keeps the kill's own reason on a re-press.
            self._flatten_reason = reason
            self._engaging = True

        canceled = 0
        closed = 0
        retries = 0
        timeouts = 0
        cancel_timeouts = 0
        not_attempted = 0
        budget_expired = False
        breaker_open = False
        residual_entries_canceled = 0
        skipped_prior_timeouts = 0
        guarded_unverified = 0
        # P.101 review 18 — of those, closes really in flight elsewhere (the
        # executor's, or one an earlier press or the app sent): not a row
        # whose re-read failed, for which no close is in flight at all.
        in_flight_held_back = 0
        # P.101 review 19 — rows held back only because the stored close
        # guards could not be read: no close is known to exist for them.
        guards_unread_not_sent = 0
        # P.101 review 19 — the post-close pass and its reads (the scoped
        # path sets them; the report-only reads run after the verify).
        _later_reads: list = []
        # P.101 review 20 — entry cancels past the residual grace: sent after
        # the verify and its retry closes (see the report-only reads).
        _late_cancels: list = []
        # P.103 round 22 (R1) — residual-sweep cancels deferred behind the
        # verify the same way: (order id, order, counted).
        _late_sweep: list = []
        _residual_reads: list = []
        _follow_breaker: set = set()
        _follow_until: float | None = None
        guarded_finished = 0
        # P.101 review 6 — rows another path closed after the book was read.
        closed_elsewhere = 0
        pending_settled = 0
        pending_unverified = 0
        # P.101 review 12/19/20 — entries (by row key) whose cancel the
        # broker's circuit breaker refused: a PENDING_FILL row's settle (its
        # read or cancel, past the budget) or the post-close cancel by id of
        # an entry still tracked as possibly working, each counted once
        # (round 19 counted a re-press's entry twice). A refused later READ is
        # not counted here: that entry is reported as possibly working and
        # unread (the rest clause). Closes refused by it set `breaker_open`.
        _breaker_refused_keys: set = set()
        # P.101 review 15 — unfilled entry orders of this install that the
        # residual sweep could not cancel (the cancel failed or timed out, or
        # the sweep stopped before them): they can still fill (in `unverified`).
        residual_uncancelled = 0
        # P.101 review 16 — this install's partly filled entry orders of no
        # open row (left working: the rest can fill, and what they filled is
        # a position no row holds); entries whose residual cancel was refused
        # as ended that had filled first (a position no row holds); 1 when the
        # open-order list could not be read (the sweep could not run); and how
        # many unconfirmed items are only an entry order that may still fill.
        residual_partial = 0
        residual_filled = 0
        open_orders_unread = 0
        entries_only_unverified = 0
        # P.101 review 17 — residual entries a read after the cancel could
        # not confirm (it may have filled or may still fill); closed rows
        # whose entry could not be read (included in `unverified`); and open
        # trades' unfilled entries still working that were not confirmed
        # cancelled (included in `pending_entries_unverified`).
        residual_unread = 0
        entry_fills_unread = 0
        pending_unfilled_uncancelled = 0
        # Close orders that filled only part of the row: never re-sent (that
        # would over-sell), but not a confirmed close either.
        partial_unverified = 0
        untracked_symbols: list[str] = []
        # P.101 review 9 — 1 when the executor's stored untracked-order
        # records could not be read (included in `unverified`).
        guards_unread_unverified = 0
        # Set once the KILL_SWITCH outcome frame is out; a flatten that
        # raises or is cancelled before that publishes an interrupted one.
        _outcome_published = False
        self._legs_unsettled = set()
        self._legs_closed = set()
        self._unverified_keys = set()
        try:
            # P.100 P0.2 — ENGAGE THE STATE BEFORE ANY BROKER I/O.
            # Blocking new entries is local and free; flattening is remote
            # and fallible. They must not share a fate: on 2026-09 a hung
            # close left the switch un-engaged for the whole hang, so the
            # engine kept accepting entries while the operator watched a
            # spinner.
            self._killed = True
            if retrying:
                # The kill is already engaged and recorded with its ORIGINAL
                # reason; a re-press must not overwrite why it was engaged —
                # but it does write the kill if the first write never landed.
                log.warning("kill.flatten_retry", reason=reason)
                await self._ensure_kill_persisted(reason)
            else:
                self._kill_persisted = await self._persist_kill_state(reason)
            if self.broadcaster is not None and not retrying:
                with contextlib.suppress(Exception):
                    self.broadcaster.publish(
                        "HEALTH",
                        {
                            "event": "KILL_SWITCH_ENGAGING",
                            "reason": reason,
                            "ts": datetime.now(UTC).isoformat(),
                        },
                    )

            own_rows = await self._own_book()

            if own_rows is None:
                # Legacy account-wide behavior (own account / no repo).
                try:
                    canceled = await self.alpaca.cancel_all_orders()
                except BrokerCallTimeout as e:
                    cancel_timeouts += 1
                    log.error("kill.cancel_all_timeout", err=str(e))
                except Exception as e:
                    log.error("kill.cancel_all_err", err=str(e))
                if retrying and self._legacy_close_all_timed_out:
                    # An earlier account-wide close timed out and may have
                    # landed; it is not re-sent from a re-press either.
                    timeouts += 1
                    # P.101 review 18 — held back like a row's timed-out close
                    # (the note names it).
                    skipped_prior_timeouts += 1
                    log.error("kill.close_all_not_resent_after_timeout")
                else:
                    try:
                        closes = await self.alpaca.close_all_positions(
                            cancel_orders=True
                        )
                        closed = len(closes)
                    except BrokerCallTimeout as e:
                        # P.100 P0.2 — never re-submitted (see the retry
                        # guard in the verify loop below).
                        timeouts += 1
                        self._legacy_close_all_timed_out = True
                        log.error("kill.close_all_timeout", err=str(e))
                    except Exception as e:
                        log.error("kill.close_all_err", err=str(e))
            else:
                own_symbols = {
                    getattr(r, "symbol", None) for r in own_rows
                } - {None}
                # P.91 Batch 5 review (KS-1, CONFIRMED HIGH) — refresh the
                # order index FIRST. `_order_index` is populated only by
                # `submit()`, at boot, and on soft_restart; a row the
                # RECONCILER adopted mid-session (crash between broker submit
                # and DB insert, or a Direction-3 re-adopt) has no entry, so
                # its working bracket legs — which carry broker-generated
                # UUID coids once the parent fills — failed all three
                # ownership tests and were skipped. The legs then held the
                # shares and `close_position(sym, qty)` was rejected for
                # insufficient qty: the kill reported success while a real
                # position stayed open and, after `pause()`, unmanaged.
                # Rebuilding from the CURRENT book closes that window for
                # every source of an OPEN row. Best-effort — a failed
                # refresh must never abort the kill.
                _rehy = getattr(self.executor, "rehydrate_order_index", None)
                if _rehy is not None:
                    try:
                        await _rehy()
                    except Exception as e:  # noqa: BLE001
                        log.warning("kill.index_refresh_failed", err=str(e))

                # P.100 P0.2 — PER-SYMBOL INTERLEAVE. One open-order
                # snapshot, then for each row: cancel THAT row's legs and
                # immediately close THAT row. The old order (cancel every
                # symbol's legs, then close row by row) meant a hang on row
                # 1 left rows 2..N naked — their stops already gone — for as
                # long as the hang lasted. Now a hang leaves every remaining
                # position still protected by its live stop.
                orders = await self._snapshot_open_orders()
                if orders is None:
                    # P.101 review 16 — this install's entry orders could not
                    # be listed, so the residual sweep cannot run: an entry of
                    # no open row may still be working (counted, not clean).
                    open_orders_unread = 1
                already: set[str] = set()
                submitted = []
                # P.101 review 17 — (row key, row, cancel its entry by id)
                # for each closed row whose entry is read after every close
                # has gone out.
                _follow: list = []
                self._press_flagged_unlisted = set()
                # P.101 review 19 — entries whose settle this press read ended
                # (key -> what they filled): not read again, and a later failed
                # read cannot mark them unread.
                _press_ended: dict = {}
                loop = asyncio.get_running_loop()
                deadline = loop.time() + KILL_FLATTEN_BUDGET_S
                # P.101 review 19 — a re-press no longer re-checks the entries
                # an earlier press left working BEFORE its closes (a cancel and
                # a read each, and on a slow broker a failed close with no stop
                # was then never re-sent): they join the post-close cancel pass.
                for i, row in enumerate(own_rows):
                    # Checked BETWEEN rows, never mid-call: an abandoned
                    # close is the one thing we cannot safely retry.
                    if loop.time() >= deadline:
                        not_attempted = len(own_rows) - i
                        budget_expired = True
                        self._unverified_keys.update(
                            self._row_key(r) for r in own_rows[i:]
                        )
                        # P.101 review 20 — a row not reached still has its
                        # entry cancelled by its id (after the closes) and
                        # read; round 19 left a partly filled one working
                        # and unreported (the sweep skips own-row entries).
                        for _ur in own_rows[i:]:
                            _uhk = self._track_booked_entry(_ur, orders)
                            if _uhk is not None:
                                _follow.append((_uhk, _ur, True))
                        log.error(
                            "kill.flatten_budget_expired",
                            budget_s=KILL_FLATTEN_BUDGET_S,
                            not_attempted=not_attempted,
                            note="rows never reached — counted as UNVERIFIED",
                        )
                        break
                    sym = getattr(row, "symbol", None)
                    prior = (
                        self._row_outcomes.get(self._row_key(row))
                        if retrying
                        else None
                    )
                    if prior is not None and prior[0] == "timeout":
                        # Its close may have landed — never re-sent.
                        timeouts += 1
                        skipped_prior_timeouts += 1
                        self._unverified_keys.add(self._row_key(row))
                        continue
                    if prior is not None and prior[0] == "submitted" and prior[1]:
                        # Verified below; a terminal no-fill is retried there.
                        # P.101 review 14 — at the qty that close was sent
                        # for: a PENDING_FILL row's close covered only what
                        # had filled, and the book row carries the entry's
                        # ordered qty (a retry sold shares it never bought).
                        # P.101 review 17 — once the trade is booked the book
                        # row's qty is what it holds: the settle's smaller
                        # close row is stale, and a retry at it left the
                        # shares the entry filled since unsold.
                        _skey = self._row_key(row)
                        _srow = self._row_close_rows.get(_skey)
                        if _srow is not None and (
                            str(getattr(row, "sm_state", "") or "").upper()
                            != "PENDING_FILL"
                        ):
                            self._row_close_rows.pop(_skey, None)
                            _srow = None
                        submitted.append(
                            (_srow if _srow is not None else row, prior[1])
                        )
                        continue
                    # P.101 review 5 — the executor may be closing this row right
                    # now (a max-hold or EOD sweep, a manual sell). Both closes
                    # passed every check and both sent the row's qty.
                    _claimed = self._claim_row(row)
                    if _claimed is False:
                        guarded_unverified += 1
                        in_flight_held_back += 1
                        self._unverified_keys.add(self._row_key(row))
                        # P.101 review 20 — its working entry is still
                        # cancelled by its id and read (held back or not).
                        _hk = self._track_booked_entry(row, orders)
                        if _hk is not None:
                            _follow.append((_hk, row, True))
                        log.error(
                            "kill.close_running_elsewhere_not_sent",
                            trade_id=getattr(row, "id", None),
                            symbol=sym,
                        )
                        continue
                    try:
                        # P.101 review 6 — the executor may have closed this row
                        # since the book was read (its guard and claim are gone
                        # by then). Re-read it now that the claim is held.
                        _open = await self._row_still_open(row)
                        if _open is None:
                            guarded_unverified += 1
                            self._unverified_keys.add(self._row_key(row))
                            _hk = self._track_booked_entry(row, orders)
                            if _hk is not None:
                                _follow.append((_hk, row, True))
                            log.error(
                                "kill.row_unreadable_not_sent",
                                trade_id=getattr(row, "id", None),
                                symbol=sym,
                            )
                            continue
                        if _open is False:
                            closed_elsewhere += 1
                            _okey = self._row_key(row)
                            self._row_outcomes[_okey] = ("closed_elsewhere", None)
                            # P.101 review 17 — measured against what the other
                            # path closed (see _elsewhere_base).
                            self._row_close_base[_okey] = self._elsewhere_base(row)
                            # P.101 review 17 — its entry is still this row's to
                            # settle: cancelled by id when it may be working, and
                            # read after every close (the sweep leaves an own
                            # row's entry alone). Round 16 did neither, and an
                            # entry still working, or shares it filled past what
                            # was closed, went unreported.
                            if str(getattr(row, "alpaca_order_id", "") or ""):
                                _follow.append(
                                    (_okey, row, self._entry_listed(row, orders))
                                )
                                self._flag_unlisted(_okey, orders)
                            log.warning(
                                "kill.row_closed_elsewhere",
                                trade_id=getattr(row, "id", None),
                                symbol=sym,
                            )
                            continue
                        # P.100 verification V21/K1 — a close already in flight
                        # for this row (the executor's timed-out close, or this
                        # switch's own close before a restart) is never sent
                        # again. The record is durable, so a rebuilt or
                        # relaunched switch honours it too. P.101 review 5 —
                        # consulted for every row reaching here, including one
                        # whose close failed on an earlier press.
                        _v = await self._guard_verdict_for(row)
                        if _v == "finished":
                            guarded_finished += 1
                            # P.101 review 17 — the executor's close for the row
                            # filled; its entry is settled like a row closed
                            # elsewhere (a booked row measured at its qty).
                            if str(getattr(row, "alpaca_order_id", "") or ""):
                                _gfkey = self._row_key(row)
                                if (
                                    str(getattr(row, "sm_state", "") or "").upper()
                                    != "PENDING_FILL"
                                ):
                                    self._row_outcomes[_gfkey] = ("closed_elsewhere", None)
                                    self._row_close_base[_gfkey] = int(
                                        getattr(row, "qty", 0) or 0
                                    )
                                _follow.append(
                                    (_gfkey, row, self._entry_listed(row, orders))
                                )
                                self._flag_unlisted(_gfkey, orders)
                            continue
                        if _v is not None and _v != "clear":
                            # P.101 review 8 — the refusal holds back a SELL.
                            # While the stored guards cannot be read, a
                            # PENDING_FILL row's resting entry is still
                            # cancelled, by its own id (no symbol-wide cancel,
                            # so no refused row loses a leg); round 7 skipped
                            # it, and a GTC entry could fill after the kill.
                            # Whatever already filled is not sold here.
                            if (
                                str(getattr(row, "sm_state", "") or "").upper() == "PENDING_FILL"
                                and getattr(self.executor, "_guards_loaded", True) is False
                            ):
                                _kind, _fq, _brk = await self._settle_pending_after_breaker(
                                    row, already, deadline
                                )
                                canceled += self._settle_cancels
                                if _brk:
                                    _breaker_refused_keys.add(self._row_key(row))
                                log.warning(
                                    "kill.pending_entry_settled_guards_unread",
                                    trade_id=getattr(row, "id", None),
                                    symbol=sym,
                                    outcome=_kind,
                                    filled_qty=_fq,
                                )
                                _gkey = self._row_key(row)
                                if _kind == "done":
                                    pending_settled += 1
                                    self._forget_rest(_gkey)
                                    continue
                                # P.101 review 14 — a rest still working is
                                # tracked here too (a re-press re-checks it; the
                                # row is counted once). Nothing is sold for the
                                # row, so every filled share is reported below.
                                if _kind == "close":
                                    self._note_rest_seen(_gkey, row, _fq)
                                    if self._last_settle_still_working:
                                        self._track_rest(_gkey, row, _fq)
                                    else:
                                        self._untrack_rest(_gkey)
                                        _press_ended[_gkey] = _fq
                                # P.101 review 9 — no close exists for this row:
                                # ("close", n) is a fill held back unsold and
                                # ("unverified", 0) an entry the broker could not
                                # report. Counted as an unverified pending entry
                                # (same total), not as a close in flight.
                                pending_unverified += 1
                                self._unverified_keys.add(_gkey)
                                if _kind == "unverified" and self._last_settle_unfilled_working:
                                    pending_unfilled_uncancelled += 1
                                log.error(
                                    "kill.pending_entry_unverified_guards_unread",
                                    trade_id=getattr(row, "id", None),
                                    symbol=sym,
                                    outcome=_kind,
                                    filled_qty=_fq,
                                    note="nothing is sold for this row while the stored close guards cannot be read",
                                )
                                continue
                            guarded_unverified += 1
                            self._unverified_keys.add(self._row_key(row))
                            _hk = self._track_booked_entry(row, orders)
                            if _hk is not None:
                                _follow.append((_hk, row, True))
                            # P.101 review 19 — held back only because the
                            # stored close guards could not be read: no close
                            # is known to be in flight for it.
                            if self._last_guard_unread:
                                guards_unread_not_sent += 1
                                log.error(
                                    "kill.close_not_sent_guards_unread",
                                    trade_id=getattr(row, "id", None),
                                    symbol=sym,
                                )
                                continue
                            in_flight_held_back += 1
                            log.error(
                                "kill.close_already_in_flight_not_resent",
                                trade_id=getattr(row, "id", None),
                                symbol=sym,
                            )
                            continue
                        # P.100 verification K2 — a row whose entry never filled
                        # has no position to close.
                        close_row = row
                        # P.101 review 14 — this row's key while its entry's
                        # rest is still working after this press's settle.
                        _rest_key: str | None = None
                        if str(getattr(row, "sm_state", "") or "").upper() == "PENDING_FILL":
                            # P.101 review 11 — cancel only the entry order
                            # itself before it is read. A symbol-wide cancel
                            # here also cancelled the stop and target legs of
                            # an entry that had already filled but was not
                            # booked yet; when the read then failed, no close
                            # went out and the position was left with no stop
                            # or target. The symbol's other orders are cancelled
                            # below only after this row's legs could be read,
                            # right before its close (P.101 review 12).
                            _entry_id = str(getattr(row, "alpaca_order_id", "") or "")
                            _entry_orders = [
                                o for o in (orders or [])
                                if _entry_id and str(getattr(o, "id", "") or "") == _entry_id
                            ]
                            if _entry_orders and sym:
                                _c, _ct = await self._cancel_ours(
                                    _entry_orders, own_symbols, only_symbol=sym, already=already,
                                )
                                canceled += _c
                                cancel_timeouts += _ct
                            _kind, _fq, _brk = await self._settle_pending_after_breaker(
                                row, already, deadline
                            )
                            canceled += self._settle_cancels
                            if _brk:
                                _breaker_refused_keys.add(self._row_key(row))
                            _pkey = self._row_key(row)
                            if _kind == "done":
                                pending_settled += 1
                                # P.101 review 14 — this press's settle is the
                                # latest word on the entry: an earlier press's
                                # record of it is replaced, never added to.
                                self._forget_rest(_pkey)
                                continue
                            if _kind == "unverified":
                                pending_unverified += 1
                                self._unverified_keys.add(_pkey)
                                # P.101 review 17 — only an entry order that may
                                # still fill (it read working, nothing filled).
                                if self._last_settle_unfilled_working:
                                    pending_unfilled_uncancelled += 1
                                continue
                            # P.101 review 14 — this press closes (or reports)
                            # every share the settle saw filled.
                            self._note_rest_seen(_pkey, row, _fq)
                            if not self._last_settle_still_working:
                                self._untrack_rest(_pkey)
                                _press_ended[_pkey] = _fq
                            else:
                                # P.101 review 13 — kept per row (a re-press
                                # re-checks it) and counted once at the end.
                                self._track_rest(_pkey, row, _fq)
                                _rest_key = _pkey
                                log.error(
                                    "kill.pending_entry_rest_still_working",
                                    trade_id=getattr(row, "id", None),
                                    symbol=sym,
                                    filled_qty=_fq,
                                    note="the filled part is closed; the rest of the entry could not be cancelled and may still fill",
                                )
                            close_row = SimpleNamespace(
                                id=getattr(row, "id", None), symbol=sym, qty=_fq,
                                side=getattr(row, "side", "BUY"),
                                # P.101 review 5 — its legs may have sold part
                                # of what filled; the close counts them.
                                alpaca_order_id=getattr(row, "alpaca_order_id", None),
                            )
                        elif str(getattr(row, "alpaca_order_id", "") or ""):
                            # P.101 review 15 — a booked row (ENTERED) can
                            # still have its entry working: a partial fill
                            # books the row at what filled and the rest keeps
                            # working at the broker. Tracked (its booked qty as
                            # what filled) when the entry was still open at the
                            # snapshot (or the snapshot could not be read), or
                            # an earlier press tracked it.
                            # P.101 review 16 — decided before the row's legs
                            # are read, so a row whose legs cannot be read still
                            # has its working entry cancelled by its id and
                            # read. Round 15 decided after the close, and such a
                            # row's entry was left working and unreported.
                            _rest_key = self._track_booked_entry(row, orders)
                        # P.100 review S01 — the breaker is open: wait out its
                        # cooldown when the budget allows, rather than letting
                        # every remaining row be refused in milliseconds.
                        wait = self._circuit_wait_s()
                        if wait > 0:
                            if loop.time() + wait < deadline:
                                log.warning(
                                    "kill.flatten_waiting_for_breaker",
                                    wait_s=round(wait, 2),
                                )
                                await asyncio.sleep(wait + 0.05)
                            else:
                                not_attempted = len(own_rows) - i
                                budget_expired = True
                                breaker_open = True
                                self._unverified_keys.update(
                                    self._row_key(r) for r in own_rows[i:]
                                )
                                # P.103 round 25 (KS-2) — as the budget break
                                # above: a row this break never reached still
                                # has its working entry cancelled by its id
                                # (after the closes) and read. Without this
                                # they were left working AND unreported — the
                                # sweep leaves a partly filled parent alone,
                                # and is itself deferred while the breaker
                                # waits.
                                for _ur in own_rows[i:]:
                                    _uhk = self._track_booked_entry(_ur, orders)
                                    if _uhk is not None:
                                        _follow.append((_uhk, _ur, True))
                                log.error(
                                    "kill.flatten_breaker_open_past_budget",
                                    wait_s=round(wait, 2),
                                    not_attempted=not_attempted,
                                )
                                break
                        # P.101 review 12 — read this row's legs before any
                        # cancel on the symbol; if that read fails, cancel
                        # nothing and send nothing (see _legs_readable).
                        if not await self._legs_readable(close_row):
                            self._settle_residual(close_row, None)
                            # P.101 review 13 — still retry the row's own
                            # still-working entry by its id (no leg): this skip
                            # used to drop the close path's last attempt at it.
                            # P.101 review 19 — in the post-close pass (a
                            # cancel by its id, then a read after every close
                            # and cancel), not here between rows.
                            if _rest_key is not None:
                                _follow.append((_rest_key, row, True))
                            log.error(
                                "kill.legs_unreadable_nothing_cancelled",
                                trade_id=getattr(row, "id", None),
                                symbol=sym,
                                note="no order of this row was cancelled except its own entry, and no close was sent",
                            )
                            continue
                        if orders and sym:
                            _c, _ct = await self._cancel_ours(
                                orders,
                                own_symbols,
                                only_symbol=sym,
                                already=already,
                            )
                            canceled += _c
                            cancel_timeouts += _ct
                        _closed, _sub, _to = await self._close_own_positions([close_row])
                        if self._last_close_circuit_refused:
                            wait = self._circuit_wait_s()
                            if wait > 0 and loop.time() + wait < deadline:
                                log.warning(
                                    "kill.close_retry_after_breaker",
                                    symbol=sym,
                                    wait_s=round(wait, 2),
                                )
                                await asyncio.sleep(wait + 0.05)
                                _closed, _sub, _to = await self._close_own_positions(
                                    [close_row]
                                )
                            if self._last_close_circuit_refused:
                                breaker_open = True
                        closed += _closed
                        submitted.extend(_sub)
                        timeouts += _to
                        _ckey = self._row_key(row)
                        if close_row is not row:
                            # P.101 review 14 — a re-press verifies and
                            # retries this close at the qty it was sent for.
                            self._row_close_rows[_ckey] = close_row
                        else:
                            # P.101 review 16 — this press closed the row as
                            # booked: a close row an earlier press kept for it
                            # (a PENDING_FILL settle's qty) is stale, and a
                            # re-press retried that smaller qty.
                            self._row_close_rows.pop(_ckey, None)
                        _eid = str(getattr(row, "alpaca_order_id", "") or "")
                        if _rest_key is not None or (close_row is row and _eid):
                            # P.101 review 14 — a still-working rest ends only
                            # on a read that shows the entry ended. Round 13
                            # ended it when a cancel of the entry had landed at
                            # any point this press, although the settle's own
                            # later re-read had shown it still working. Read
                            # after the close, so the close is never delayed.
                            # P.101 review 16 — a booked row's entry is read
                            # even when it was not open at the snapshot: an
                            # entry that went on filling after the row was
                            # booked (a missed fill event) had ended before the
                            # snapshot, and its shares past the booked qty were
                            # never read or reported.
                            # P.101 review 17 — read after every row's close has
                            # gone out: one read per row between closes used up
                            # the budget on a slow broker and left later rows
                            # unreached. A booked row whose entry may still be
                            # working is cancelled by its id first: with the
                            # open-order list unreadable nothing else cancelled
                            # it, and the entry kept buying after the kill.
                            _follow.append(
                                (_ckey, row, close_row is row and _rest_key is not None)
                            )
                    finally:
                        if _claimed:
                            self._release_row(row)

                # P.101 review 17 — each closed row's entry is read (what it
                # filled, and whether it ended) within the residual grace, and
                # one that may still be working is cancelled by its id.
                # P.101 review 18 — every cancel goes out first: here only the
                # entries that may still be working (read once, cancelled by
                # id when the read does not show them ended), then the residual
                # sweep's cancels; the report-only reads (entries that ended,
                # re-reads after a landed cancel, the sweep's orders) come
                # after all of them, in whatever grace is left. Round 17 read
                # every closed trade's entry first, and on a slow broker the
                # sweep ran out of grace before cancelling orders that could
                # still fill. A re-press adds the entries an earlier press
                # could not read here, after its closes (round 17 read them
                # before its first close, and a slow broker used up the
                # budget before a failed close was re-sent).
                # P.101 review 19 — and no read at all before a cancel: an
                # entry that may still be working is cancelled by its own id
                # (always safe: an order that already ended answers 404/422)
                # and read later. Round 18 read it first, and with the open-order
                # list unreadable (every booked entry flagged) those reads used
                # up the grace before the sweep cancelled an orphan entry; a
                # cancel refused because the entry had just filled also left the
                # stale pre-cancel read as the entry's last word. A re-press adds
                # the entries an earlier press left working (cancelled here, so
                # a failed close is re-sent first) and those it could not read.
                _follow_until = deadline + KILL_RESIDUAL_GRACE_S
                if retrying:
                    for _tk, _tr in list(self._entry_rest_working.items()):
                        _follow.append((_tk, _tr, True))
                    for _uk, _ur in list(self._entry_unread.items()):
                        _follow.append((_uk, _ur, False))
                # P.103 (K2) — an open-order list the start of the flatten
                # could not read is read again HERE, before these cancels
                # (round 20 read it after them). With the list unreadable
                # every booked entry was flagged, and their cancels by id
                # (each refused: the entries had long ended) used up the
                # grace, so the list was never read again and the residual
                # sweep never cancelled an orphan unfilled entry. An entry
                # flagged only because the list was unreadable, and not open
                # in the list read now, gets no cancel: it is read (report
                # only) and no longer tracked as possibly working.
                _list_reread = False
                if orders is None and (
                    self._circuit_wait_s() <= 0
                    and loop.time() < deadline + KILL_RESIDUAL_GRACE_S
                ):
                    _list_reread = True
                    orders = await self._snapshot_open_orders()
                    if orders is not None:
                        open_orders_unread = 0
                _not_open_now: set = set()
                if orders is not None and self._press_flagged_unlisted:
                    _open_ids = {str(getattr(o, "id", "") or "") for o in orders}
                    # P.103 round 22 (R2) — a row found closed during the press
                    # is not tracked: its row is the follow item's.
                    _follow_rows = {_k: _r for _k, _r, _c in _follow}
                    for _uk in self._press_flagged_unlisted:
                        _urow = self._rest_rows.get(_uk) or _follow_rows.get(_uk)
                        if _urow is not None and str(
                            getattr(_urow, "alpaca_order_id", "") or ""
                        ) not in _open_ids:
                            _not_open_now.add(_uk)
                            self._untrack_rest(_uk)
                # One item per key: the first row seen, flags OR-ed.
                _merged: dict = {}
                for _fkey, _frow, _fcancel in _follow:
                    if _fkey in _merged:
                        _merged[_fkey] = (_merged[_fkey][0], _merged[_fkey][1] or bool(_fcancel))
                    else:
                        _merged[_fkey] = (_frow, bool(_fcancel))
                for _nk in _not_open_now:
                    if _nk in _merged:
                        _merged[_nk] = (_merged[_nk][0], False)
                _past_grace_logged = False
                # P.103 (K1) — these cancels stop at the first that fails for
                # a reason other than the order having ended, or while the
                # breaker is waiting; the rest go out after the verify and its
                # re-sent closes. Round 20 sent them all here: failing ones
                # could open the breaker, and the verify then did not re-send
                # a failed close (a position with no stop).
                _grace_stopped = False
                _deferred_n = 0
                # P.103 round 24 (kill#1) — a failed cancel defers the rest
                # only when there is a close for the verify to re-send: one
                # was sent this press, the broker can be asked about it, and
                # the flatten's budget has not blown (past it the verify
                # re-sends nothing — see `retry_rows and not budget_expired`).
                # With none of that, deferring protected nothing and handed
                # them to the late pass, which stops at its FIRST failure — so
                # entry orders round 21 cancelled here were left working. The
                # breaker's own wait still defers them.
                # P.103 round 25 (KS-1) — `budget_expired` added: rounds 23/24
                # read `submitted` alone, so a press that blew its budget
                # after some closes still deferred, and the verify it was
                # waiting for could not re-send anything.
                _closes_to_verify = (
                    bool(submitted)
                    and not budget_expired
                    and getattr(self.alpaca, "get_order", None) is not None
                )
                # _later_reads: (key, row, poll, filled floor, may_work)
                for _fkey, (_frow, _fcancel) in _merged.items():
                    if _fkey in _press_ended:
                        self._settle_follow(
                            _fkey, _frow, "ended", _press_ended[_fkey], _fcancel,
                        )
                        continue
                    _feid = str(getattr(_frow, "alpaca_order_id", "") or "")
                    _fpoll = bool(_feid and _feid in already)
                    if not _fcancel or not _feid or _fpoll:
                        _later_reads.append((_fkey, _frow, _fpoll, None, _fcancel))
                        continue
                    if loop.time() >= _follow_until:
                        # P.101 review 20 — past the grace the entry is still
                        # cancelled by its id, after the verify and its retry
                        # closes (a failed close with no stop goes first);
                        # only its read is skipped, so it stays reported as
                        # possibly working. Round 19 sent no cancel at all
                        # and left it working. Round 20's first design sent
                        # the cancels here, ahead of the retry closes: failed
                        # cancels could open the breaker and the verify then
                        # did not re-send a failed close.
                        if not _past_grace_logged:
                            _past_grace_logged = True
                            log.error(
                                "kill.entry_cancels_past_grace",
                                note=(
                                    "cancelled by id after the verify; not "
                                    "read, so still reported as possibly working"
                                ),
                            )
                        _late_cancels.append((_fkey, _frow))
                        continue
                    if (_closes_to_verify and _grace_stopped) or (
                        self._circuit_wait_s() > 0
                    ):
                        _deferred_n += 1
                        _late_cancels.append((_fkey, _frow))
                        continue
                    self._last_rest_circuit_refused = False
                    _landed = await self._cancel_entry_by_id(_frow, already)
                    canceled += _landed
                    if self._last_cancel_timed_out:
                        cancel_timeouts += 1
                    if self._last_rest_circuit_refused:
                        _follow_breaker.add(_fkey)
                    _later_reads.append((_fkey, _frow, bool(_landed), None, True))
                    if self._last_cancel_failed:
                        _grace_stopped = True
                if _deferred_n:
                    log.error(
                        "kill.entry_cancels_deferred",
                        count=_deferred_n,
                        note=(
                            "a cancel failed or the breaker is waiting; the rest "
                            "are sent after the verify's re-sent closes, stopping "
                            "at the first that fails (those not sent are "
                            "reported as possibly working)"
                        ),
                    )

                # P.100 review S00 — cancel this install's still-unfilled
                # ENTRY orders that the per-row pass did not reach. The pass
                # only cancels orders on symbols with an OPEN row, so when the
                # book read failed (no rows at all) or the budget stopped it,
                # a working limit entry stamped by this install stayed live
                # and could fill AFTER the kill, opening a new position. Only
                # our own instance-prefixed PARENT orders qualify: those are
                # unfilled entries by construction (exits go out through
                # `close_position` with broker ids, and protective legs carry
                # broker ids too), so no position loses its stop. A partially
                # filled parent is left alone — part of it is a position.
                # P.101 review 16 — an open-order list the start of the flatten
                # could not read (often a breaker the row loop has since waited
                # out) is read again for the sweep, within its grace; while it
                # stays unreadable the flatten is not confirmed.
                # P.103 (K2) — not read a second time when the read above
                # was attempted and failed.
                if orders is None and not _list_reread and (
                    self._circuit_wait_s() <= 0
                    and loop.time() < deadline + KILL_RESIDUAL_GRACE_S
                ):
                    orders = await self._snapshot_open_orders()
                    if orders is not None:
                        open_orders_unread = 0
                if orders:
                    prefix, _ids = self._ownership_ctx()
                    cancel = getattr(self.alpaca, "cancel_order", None)
                    # P.101 review 15 — an own row's entry is settled and
                    # reported per row, so it is not counted here again.
                    _own_entry_ids = {
                        str(getattr(r, "alpaca_order_id", "") or "")
                        for r in own_rows
                    }
                    # P.101 review 16 — nor the entries of rows the kill
                    # settled, tracked or read (a row that left the book still
                    # has its entry reported per row), nor orders on a symbol
                    # the executor's untracked-order records already report.
                    _row_entry_ids = _own_entry_ids | {
                        str(getattr(r, "alpaca_order_id", "") or "")
                        for r in self._rest_rows.values()
                    }
                    _untracked_now = self._untracked_symbols_now()
                    _sweep_stopped = False
                    # P.103 round 22 (R1) — the sweep stops and defers like the
                    # entry cancels above (K1): once one of those failed, at
                    # its own first failure other than an ended-order refusal,
                    # or while the breaker is waiting, the rest go out after
                    # the verify and its re-sent closes. Round 21 kept sending
                    # them here: failing orphan cancels could open the breaker,
                    # and the verify then did not re-send a failed close (a
                    # position with no stop). Past the grace it still stops.
                    _sweep_failed = False
                    # P.103 round 23 (kill#0) — a failure defers the rest only
                    # when there is a close to protect: one was sent this press
                    # and the broker can be asked about it (the verify reads,
                    # and may re-send, only those). With none (no open trade,
                    # a failed book read, every trade held back) the verify
                    # does nothing, so deferring protected nothing, and the
                    # late sweep's stop at its first failure left entry orders
                    # working that round 21 cancelled here. The breaker's own
                    # wait still defers them. Round 24 hoisted the same test
                    # above the K1 entry cancels, which defer for the same
                    # reason.
                    if prefix and cancel is not None:
                        for o in orders:
                            oid = str(getattr(o, "id", "") or "")
                            if not oid or oid in already:
                                continue
                            coid = str(getattr(o, "client_order_id", "") or "")
                            if not coid.startswith(prefix):
                                continue
                            status = str(getattr(o, "status", "") or "").lower()
                            # P.101 review 15 — an unfilled entry whose cancel
                            # did not land can still fill after the kill; it
                            # was left out of the report (P.100 S00), so the
                            # kill read as complete.
                            _counted = (
                                oid not in _row_entry_ids
                                and str(getattr(o, "symbol", "") or "")
                                not in _untracked_now
                            )
                            if "partial" in status:
                                # P.101 review 16 — left working (part of it
                                # is a position) but counted: its rest can fill
                                # after the kill, and what it filled is held by
                                # no row. Round 15 dropped the count, and the
                                # kill read as complete.
                                if _counted:
                                    residual_partial += 1
                                log.warning(
                                    "kill.residual_entry_partially_filled_left",
                                    order=oid,
                                    symbol=getattr(o, "symbol", None),
                                    counted=_counted,
                                )
                                continue
                            if _sweep_stopped or (
                                loop.time() >= deadline + KILL_RESIDUAL_GRACE_S
                            ):
                                if not _sweep_stopped:
                                    log.error(
                                        "kill.residual_entry_sweep_stopped",
                                        note="past the budget grace",
                                    )
                                    _sweep_stopped = True
                                # P.101 review 18 — read later if time allows:
                                # not sent a cancel, and it may have filled since
                                # the snapshot.
                                if _counted:
                                    _residual_reads.append((oid, o, "not_sent"))
                                continue
                            if self._circuit_wait_s() > 0 or (
                                _closes_to_verify
                                and (_grace_stopped or _sweep_failed)
                            ):
                                _late_sweep.append((oid, o, _counted))
                                continue
                            try:
                                await cancel(oid)
                                residual_entries_canceled += 1
                                already.add(oid)
                                # P.101 review 17 — an accepted cancel is not an
                                # ended order: it may sit in pending_cancel and
                                # fill, and it may have filled before the cancel.
                                # P.101 review 18 — read after every cancel has
                                # gone out (below).
                                if _counted:
                                    _residual_reads.append((oid, o, "accepted"))
                            except BrokerCallTimeout:
                                cancel_timeouts += 1
                                _sweep_failed = True
                                # P.101 review 18 — read too: it may have filled
                                # (round 17 called it unfilled without a read).
                                if _counted:
                                    _residual_reads.append((oid, o, "timed_out"))
                                log.error("kill.residual_cancel_timeout", order=oid)
                            except Exception as e:  # noqa: BLE001
                                if not _is_order_state_reject(e):
                                    _sweep_failed = True
                                    if _counted:
                                        _residual_reads.append((oid, o, "failed"))
                                        log.error(
                                            "kill.residual_cancel_failed",
                                            order=oid, err=str(e),
                                        )
                                elif _counted:
                                    # 404/422: the order already ended. P.101
                                    # review 16 — perhaps FILLED before the
                                    # cancel, so read it: filled shares are a
                                    # position no row holds, and an order that
                                    # cannot be read may still be working.
                                    # P.101 review 19 — the broker's refusal
                                    # text is kept in the log.
                                    log.warning(
                                        "kill.residual_cancel_refused",
                                        order=oid, err=str(e),
                                    )
                                    _residual_reads.append((oid, o, "refused"))
                        if residual_entries_canceled:
                            canceled += residual_entries_canceled
                            log.warning(
                                "kill.residual_entries_canceled",
                                count=residual_entries_canceled,
                            )
                        if _late_sweep:
                            log.error(
                                "kill.residual_entry_cancels_deferred",
                                count=len(_late_sweep),
                                note=(
                                    "a cancel failed or the breaker is waiting; "
                                    "these are sent after the verify and its "
                                    "re-sent closes, stopping at the first that "
                                    "fails (those not sent are reported as "
                                    "possibly working or unread; an entry of a "
                                    "trade is reported with its trade)"
                                ),
                            )

            # P.91 Batch 7 review — how many of our closes we could NOT
            # confirm. `positions_closed` counts SUBMITTED closes, so a
            # partial flatten (2 of 3 rows) still reported an unqualified
            # success to the operator. None = the verify itself failed, so
            # "flat" is unknown rather than confirmed.
            unverified: int | None = None

            if own_rows is None:
                # Legacy account-wide verify: positions flat; one retry on
                # remainder (own account — no foreign qty ambiguity).
                for attempt in (1, 2):
                    try:
                        remaining = await self.alpaca.list_positions()
                    except Exception as e:
                        log.warning("kill.verify_err", err=str(e))
                        break
                    if not remaining:
                        unverified = 0
                        break
                    unverified = len(remaining)
                    retries += 1
                    log.warning(
                        "kill.positions_remaining_retrying",
                        attempt=attempt,
                        count=len(remaining),
                    )
                    if timeouts:
                        # P.100 P0.2 — the first flatten TIMED OUT. It may
                        # well have reached the broker; re-submitting could
                        # close positions twice. Report unverified instead.
                        log.error(
                            "kill.close_all_not_retried_after_timeout",
                            remaining=len(remaining),
                        )
                        break
                    try:
                        closes = await self.alpaca.close_all_positions(
                            cancel_orders=True
                        )
                        closed += len(closes)
                    except BrokerCallTimeout as e:
                        timeouts += 1
                        log.error("kill.close_all_retry_timeout", err=str(e))
                        break
                    except Exception as e:
                        log.error("kill.close_retry_err", err=str(e))
            else:
                # P.90 review — ORDER-STATUS verify for the scoped path.
                # The old position-based verify treated ANY residual
                # aggregate qty on an own symbol as "ours still open"; on
                # a shared symbol the FOREIGN install's qty kept it
                # non-empty forever, and the retry re-submitted
                # close_position(sym, qty=row.qty) against foreign shares
                # (up to 2x per symbol — selling shares we do not own,
                # in the emergency path). Verify the CLOSE ORDERS
                # instead: a filled close order means OUR qty is out,
                # regardless of what foreign qty remains. Retry ONLY rows
                # whose close order is terminal-without-fill or whose
                # submission failed. A partial fill is never re-sent
                # (re-selling row.qty on a partial would over-sell; the
                # reconciler's fill sync trues up the remainder), and it
                # is not a confirmed close: a working partial is re-read,
                # and one still partial, or a terminal partial, counts as
                # unverified.
                pending = list(submitted)
                rows_by_key = {self._row_key(r): r for r in own_rows}
                get_order = getattr(self.alpaca, "get_order", None)
                for attempt in (1, 2):
                    if not pending or get_order is None:
                        break
                    await asyncio.sleep(self._verify_delay_s)
                    still_pending: list[tuple[object, str | None]] = []
                    retry_rows: list = []
                    for row, oid in pending:
                        if not oid:
                            retry_rows.append(row)
                            continue
                        try:
                            ref = await get_order(oid)
                        except Exception as e:
                            log.warning(
                                "kill.verify_order_err", order=oid, err=str(e)
                            )
                            still_pending.append((row, oid))
                            continue
                        status = str(getattr(ref, "status", "") or "").lower()
                        try:
                            filled_qty = float(getattr(ref, "filled_qty", 0) or 0)
                        except (TypeError, ValueError):
                            filled_qty = 0.0
                        try:
                            order_qty = float(
                                getattr(ref, "qty", None)
                                or getattr(row, "qty", 0)
                                or 0
                            )
                        except (TypeError, ValueError):
                            order_qty = 0.0
                        if status in ("filled", "closed") or (
                            order_qty > 0 and filled_qty >= order_qty
                        ):
                            continue  # our qty is out
                        partial = (
                            filled_qty > 0
                            or (getattr(ref, "filled_avg_price", None) or 0) > 0
                        )
                        terminal = status in (
                            "canceled", "cancelled", "rejected", "expired",
                            "done_for_day",
                        )
                        if partial and terminal:
                            # Part of the row is still open and nothing is
                            # working on it; not re-sent (see above).
                            partial_unverified += 1
                            self._unverified_keys.add(self._row_key(row))
                            log.warning(
                                "kill.close_partially_filled",
                                order=oid,
                                status=status,
                                filled_qty=filled_qty,
                                order_qty=order_qty,
                            )
                        elif partial:
                            still_pending.append((row, oid))  # still filling
                        elif terminal:
                            # P.103 (K3) — accepted, then ended with nothing
                            # filled: unless re-sent below, the kill closed
                            # nothing for this row.
                            self._close_ended_unfilled.add(str(oid))
                            retry_rows.append(row)
                        else:
                            still_pending.append((row, oid))  # still working
                    _wait = self._circuit_wait_s() if retry_rows else 0.0
                    if retry_rows and not budget_expired and _wait > 0:
                        if loop.time() + _wait < deadline:
                            await asyncio.sleep(_wait + 0.05)
                        else:
                            breaker_open = True
                            still_pending.extend((r, None) for r in retry_rows)
                            retry_rows = []
                    # P.101 review 5 — a retry is a second close for the row:
                    # not while the executor is closing it, and not over a
                    # close the executor sent (and guarded) in the meantime.
                    _retry_claims: list = []
                    # P.101 review 6 — every claim is taken inside the try
                    # that releases it: a cancel during a guard read leaked
                    # the claim, and the row could then never be closed.
                    try:
                        if retry_rows and not budget_expired:
                            _kept = []
                            for r in retry_rows:
                                _c = self._claim_row(r)
                                if _c is False:
                                    guarded_unverified += 1
                                    in_flight_held_back += 1
                                    self._unverified_keys.add(self._row_key(r))
                                    continue
                                if _c:
                                    _retry_claims.append(r)
                                _open = await self._row_still_open(r)
                                if _open is None:
                                    guarded_unverified += 1
                                    self._unverified_keys.add(self._row_key(r))
                                    continue
                                if _open is False:
                                    closed_elsewhere += 1
                                    self._row_outcomes[self._row_key(r)] = (
                                        "closed_elsewhere", None
                                    )
                                    # P.101 review 17 — measured against what
                                    # the other path closed (the re-read row),
                                    # never a PENDING_FILL row's ordered qty.
                                    self._row_close_base[self._row_key(r)] = (
                                        self._elsewhere_base(
                                            rows_by_key.get(self._row_key(r), r)
                                        )
                                    )
                                    continue
                                _v = await self._guard_verdict_for(
                                    rows_by_key.get(self._row_key(r), r)
                                )
                                if _v == "finished":
                                    guarded_finished += 1
                                    # P.101 review 18 — as in the row loop: the
                                    # executor's close filled; a booked row is
                                    # measured at its booked qty (its entry was
                                    # read after this press's closes).
                                    _vrow = rows_by_key.get(self._row_key(r), r)
                                    if str(getattr(_vrow, "alpaca_order_id", "") or "") and (
                                        str(getattr(_vrow, "sm_state", "") or "").upper()
                                        != "PENDING_FILL"
                                    ):
                                        self._row_outcomes[self._row_key(r)] = (
                                            "closed_elsewhere", None
                                        )
                                        self._row_close_base[self._row_key(r)] = int(
                                            getattr(_vrow, "qty", 0) or 0
                                        )
                                    continue
                                if _v is not None and _v != "clear":
                                    guarded_unverified += 1
                                    self._unverified_keys.add(self._row_key(r))
                                    # P.101 review 19 — as in the row loop.
                                    if self._last_guard_unread:
                                        guards_unread_not_sent += 1
                                        log.error(
                                            "kill.close_retry_not_sent_guards_unread",
                                            trade_id=getattr(r, "id", None),
                                            symbol=getattr(r, "symbol", None),
                                        )
                                        continue
                                    in_flight_held_back += 1
                                    log.error(
                                        "kill.close_retry_guarded_not_resent",
                                        trade_id=getattr(r, "id", None),
                                        symbol=getattr(r, "symbol", None),
                                    )
                                    continue
                                _kept.append(r)
                            retry_rows = _kept
                        if retry_rows and not budget_expired:
                            retries += 1
                            log.warning(
                                "kill.close_retry",
                                attempt=attempt,
                                count=len(retry_rows),
                            )
                            try:
                                _c, resub, _to = await self._close_own_positions(
                                    retry_rows
                                )
                                closed += _c
                                timeouts += _to
                                still_pending.extend(resub)
                            except Exception as e:
                                log.error("kill.close_retry_err", err=str(e))
                        elif retry_rows:
                            # P.100 P0.2 — the flatten already blew its budget;
                            # re-submitting into a stuck broker would only add
                            # more unverifiable closes. Count them instead.
                            still_pending.extend((r, None) for r in retry_rows)
                    finally:
                        for r in _retry_claims:
                            self._release_row(r)
                    pending = still_pending
                # P.101 review 18 — the report-only reads, after every close
                # and cancel, in whatever grace is left. A closed row's entry
                # not read in time is counted as unread; one that may still be
                # working is also tracked as working. A residual order not read
                # in time is counted as unread (it may have filled or may still
                # fill).
                # P.101 review 19 — after the verify and its retry closes too:
                # round 18 read them first, and a failed close with no stop
                # waited behind reads that only report.
                # P.101 review 20 — first the entry cancels deferred past the
                # grace. They stop at the first that fails for a reason other
                # than the order having ended (a timeout, a breaker refusal,
                # an error): each failure counts toward the broker's circuit
                # breaker, and the rest are reported as possibly working. A
                # slow broker that answers still gets every cancel (each is
                # bounded by its own timeout).
                _late_stopped = 0
                _late_halted = False
                # P.103 round 25 (KS-3) — these cancels were deferred because
                # the breaker was waiting; wait it out once here when the
                # grace left allows, as the row loop does. A refusal costs
                # nothing at the broker but cancels nothing either.
                if (_late_cancels or _late_sweep) and _follow_until is not None:
                    _lwait = self._circuit_wait_s()
                    if _lwait > 0 and loop.time() + _lwait + 0.05 < _follow_until:
                        log.warning(
                            "kill.late_cancels_waiting_for_breaker",
                            wait_s=round(_lwait, 2),
                        )
                        await asyncio.sleep(_lwait + 0.05)
                for _li, (_fkey, _frow) in enumerate(_late_cancels):
                    # P.103 round 24 (kill#0) — an entry the residual sweep
                    # (or an earlier cancel this press) already cancelled by
                    # id is landed, not failed: `_cancel_entry_by_id` answers
                    # 0 for an id in `already` without setting the
                    # ended-refusal flag, so the stop rule below would halt
                    # every cancel after it. The in-grace pass guards the same
                    # case with `_fpoll`; read it polled, as that pass does.
                    _leid = str(getattr(_frow, "alpaca_order_id", "") or "")
                    if _leid and _leid in already:
                        _later_reads.append((_fkey, _frow, True, None, True))
                        continue
                    self._last_rest_circuit_refused = False
                    _landed = await self._cancel_entry_by_id(_frow, already)
                    canceled += _landed
                    if self._last_cancel_timed_out:
                        cancel_timeouts += 1
                    if self._last_rest_circuit_refused:
                        _follow_breaker.add(_fkey)
                    _later_reads.append((_fkey, _frow, bool(_landed), None, True))
                    # P.103 round 25 (KS-3) — a refusal by the client's own
                    # circuit breaker is not a broker failure: it is raised
                    # before the request and never counts toward the breaker,
                    # so stopping on it protected nothing and discarded every
                    # remaining cancel, the deferred sweep included. Each
                    # later cancel is tried (free if refused, sent if the
                    # breaker closed); only a real failure still stops.
                    if (
                        not _landed
                        and not getattr(self, "_last_cancel_refused_ended", False)
                        and not self._last_rest_circuit_refused
                    ):
                        for _sk, _sr in _late_cancels[_li + 1:]:
                            _later_reads.append((_sk, _sr, False, None, True))
                        _late_stopped = len(_late_cancels) - _li - 1
                        _late_halted = True
                        break
                if _late_stopped:
                    log.error(
                        "kill.late_entry_cancels_stopped",
                        not_sent=_late_stopped,
                        note="reported as possibly working",
                    )
                # P.103 round 22 (R1) — then the residual-sweep cancels the
                # sweep deferred, with the same stop rule: none once a late
                # cancel above failed or while the breaker is waiting, and
                # none after the first that fails for a reason other than
                # the order having ended. Each is read below however it went.
                if _late_sweep:
                    _ls_cancel = getattr(self.alpaca, "cancel_order", None)
                    _ls_landed = 0
                    _ls_not_sent = 0
                    for _soid, _so, _scounted in _late_sweep:
                        if _soid in already:
                            continue
                        if (
                            _late_halted
                            or _ls_cancel is None
                            or self._circuit_wait_s() > 0
                        ):
                            _late_halted = True
                            _ls_not_sent += 1
                            if _scounted:
                                _residual_reads.append((_soid, _so, "not_sent"))
                            continue
                        try:
                            await _ls_cancel(_soid)
                        except BrokerCallTimeout:
                            cancel_timeouts += 1
                            _late_halted = True
                            if _scounted:
                                _residual_reads.append((_soid, _so, "timed_out"))
                            log.error("kill.residual_cancel_timeout", order=_soid)
                            continue
                        except Exception as e:  # noqa: BLE001
                            if _is_order_state_reject(e):
                                if _scounted:
                                    log.warning(
                                        "kill.residual_cancel_refused",
                                        order=_soid, err=str(e),
                                    )
                                    _residual_reads.append((_soid, _so, "refused"))
                            else:
                                _late_halted = True
                                if _scounted:
                                    _residual_reads.append((_soid, _so, "failed"))
                                    log.error(
                                        "kill.residual_cancel_failed",
                                        order=_soid, err=str(e),
                                    )
                            continue
                        _ls_landed += 1
                        already.add(_soid)
                        if _scounted:
                            _residual_reads.append((_soid, _so, "accepted"))
                    if _ls_landed:
                        residual_entries_canceled += _ls_landed
                        canceled += _ls_landed
                        log.warning(
                            "kill.late_residual_entries_canceled",
                            count=_ls_landed,
                        )
                    if _ls_not_sent:
                        log.error(
                            "kill.late_residual_cancels_stopped",
                            not_sent=_ls_not_sent,
                            note=(
                                "reported as possibly working or unread (an "
                                "entry of a trade is reported with its trade)"
                            ),
                        )
                if _follow_until is not None:
                    for _lk, _lrow, _lpoll, _lprior, _lmay in _later_reads:
                        if loop.time() >= _follow_until:
                            self._settle_follow(_lk, _lrow, "unknown", _lprior, _lmay)
                            continue
                        _lst, _lfq = await self._read_entry_rest(
                            _lrow, poll=_lpoll, deadline=_follow_until,
                        )
                        if _lprior is not None:
                            _lfq = max(int(_lfq or 0), int(_lprior))
                        self._settle_follow(_lk, _lrow, _lst, _lfq, _lmay)
                    # P.101 review 19 — a post-close cancel the breaker refused,
                    # for an entry still tracked as possibly working.
                    _breaker_refused_keys |= (
                        _follow_breaker & set(self._entry_rest_working)
                    )
                    for _roid, _ro, _rhow in _residual_reads:
                        if loop.time() >= _follow_until:
                            _rst, _rfq = "unknown", None
                        else:
                            _rst, _rfq = await self._read_entry_rest(
                                SimpleNamespace(alpaca_order_id=_roid),
                                poll=_rhow == "accepted",
                                deadline=_follow_until,
                            )
                        _rv = self._residual_verdict(_rst, _rfq)
                        if _rv == "partial":
                            residual_partial += 1
                        elif _rv == "filled":
                            residual_filled += 1
                            log.error(
                                "kill.residual_entry_filled_unowned",
                                order=_roid,
                                symbol=getattr(_ro, "symbol", None),
                                filled_qty=_rfq,
                                how=_rhow,
                                note=(
                                    "an entry order of this install filled with no "
                                    "open trade; the kill did not close it"
                                ),
                            )
                        elif _rv == "working":
                            residual_uncancelled += 1
                        elif _rv == "unread":
                            residual_unread += 1
                        if _rv is not None:
                            log.error(
                                "kill.residual_entry_read",
                                order=_roid,
                                symbol=getattr(_ro, "symbol", None),
                                how=_rhow,
                                state=_rst,
                                verdict=_rv,
                                filled_qty=_rfq,
                            )
                # P.101 review 16 — after every close this press sent.
                self._derive_rest_filled()
                if get_order is not None and not self._own_book_read_failed:
                    # Only claim a verdict when we could actually ask the
                    # broker AND we know what we were supposed to close.
                    # Without `get_order`, or when the OPEN-book read failed
                    # (so `own_rows` is an empty list we do NOT trust),
                    # "flat" is unknowable and `unverified` stays None.
                    #
                    # P.100 P0.2 — a timed-out close and a row the budget
                    # never reached are BOTH unverified. Folding them in
                    # here is what makes an early stop report
                    # `complete: false` instead of reading as a clean kill.
                    # P.101 review 13 — a row whose entry rest is still
                    # working counts once, not again when it is also unsettled
                    # or its close is unconfirmed. P.101 review 14 — nor when
                    # it is counted any other way this press (a timed-out,
                    # partial, guarded, unverified or unreached row); the same
                    # holds for shares its entry bought after the settle.
                    _pend_keys = {self._row_key(r) for r, _ in pending}
                    _rest_extra = (
                        (
                            set(self._entry_rest_working)
                            | set(self._entry_rest_filled)
                            | set(self._elsewhere_extra)
                        )
                        - set(self._legs_unsettled)
                        - _pend_keys
                        - self._unverified_keys
                    )
                    # P.101 review 17 — closed rows whose entry could not be
                    # read, once (not when already counted another way).
                    _unread_extra = (
                        set(self._entry_unread)
                        - set(self._legs_unsettled)
                        - _pend_keys
                        - self._unverified_keys
                        - _rest_extra
                    )
                    entry_fills_unread = len(_unread_extra)
                    unverified = (
                        len(pending) + timeouts + not_attempted
                        + guarded_unverified + pending_unverified
                        + partial_unverified + len(self._legs_unsettled)
                        + len(_rest_extra) + residual_uncancelled
                        + residual_partial + residual_filled + open_orders_unread
                        + residual_unread + entry_fills_unread
                    )
                    # P.101 review 16 — how many of those are only an entry
                    # order that may still fill (no position unconfirmed); the
                    # kill note leads with that when they are all of it.
                    # P.101 review 17 — with an open trade's unfilled entry
                    # that reads working and was not confirmed cancelled.
                    # P.101 review 18 — not an entry whose latest read failed
                    # (it may have filled past the close), nor shares past a
                    # trade closed outside the kill.
                    entries_only_unverified = (
                        len(
                            _rest_extra
                            - set(self._entry_rest_filled)
                            - set(self._elsewhere_extra)
                            - set(self._entry_unread)
                        )
                        + residual_uncancelled + open_orders_unread
                        + pending_unfilled_uncancelled
                    )
                if self._last_close_circuit_refused:
                    breaker_open = True
                if pending or timeouts or not_attempted:
                    log.warning(
                        "kill.close_orders_unverified",
                        count=len(pending),
                        timeouts=timeouts,
                        not_attempted=not_attempted,
                    )

            # P.100 verification K3 — a LIVE submit whose outcome is unknown
            # may be a real position the book cannot see. The kill cannot
            # close what it cannot size, so it must not report flat.
            #
            # P.101 review 9 — those records are stored with the executor's
            # guards and reach memory only once a guard read succeeds. With no
            # own row to read them for (or only PENDING_FILL rows settled
            # without a read), an unreadable store left memory empty and the
            # kill reported flat. Read them now; while they still cannot be
            # read, the flatten is not confirmed.
            if await self._executor_guards_unread():
                guards_unread_unverified = 1
                log.error(
                    "kill.untracked_orders_unreadable",
                    note=(
                        "the stored executor guards could not be read - a broker "
                        "order the book cannot see may be a live position; the "
                        "flatten is not confirmed"
                    ),
                )
            _untracked = getattr(self.executor, "untracked_symbols", None)
            if callable(_untracked):
                try:
                    untracked_symbols = sorted(str(s) for s in _untracked())
                except Exception:  # noqa: BLE001
                    untracked_symbols = []
            if untracked_symbols and isinstance(unverified, int):
                unverified += len(untracked_symbols)
            if guards_unread_unverified and isinstance(unverified, int):
                unverified += guards_unread_unverified
            if self.broadcaster is not None:
                # `positions_closed` counts close orders SENT (a resend counts
                # again). Say whether the flatten was confirmed, with the same
                # rule the kill API uses, so a toast can't read an incomplete
                # kill as a clean one.
                _own_rows_n = 0 if own_rows is None else len(own_rows)
                _frame_incomplete = kill_result_incomplete({
                    "own_book_read_failed": bool(self._own_book_read_failed),
                    "unverified": unverified,
                    "own_rows": _own_rows_n,
                    "positions_closed": closed,
                    "timeouts": timeouts,
                    "not_attempted": not_attempted,
                    "budget_expired": budget_expired,
                })
                self.broadcaster.publish(
                    "HEALTH",
                    {
                        "event": "KILL_SWITCH",
                        # A re-press reports under the reason the kill was
                        # engaged for, so its outcome replaces that kill's
                        # toast rather than being read as a new kill.
                        "reason": (self._kill_reason or reason) if retrying else reason,
                        "retry": retrying,
                        "orders_canceled": canceled,
                        "positions_closed": closed,
                        "own_rows": _own_rows_n,
                        "unverified": unverified,
                        "complete": not _frame_incomplete,
                        "ts": datetime.now(UTC).isoformat(),
                    },
                )
                _outcome_published = True
                self.broadcaster.publish(
                    "LOGS",
                    {
                        "ts": datetime.now(UTC).isoformat(),
                        "level": "CRITICAL",
                        "module": "executor.kill",
                        "message": f"KILL SWITCH ENGAGED ({reason}) — "
                        f"canceled {canceled} orders, submitted {closed} close orders"
                        + (" — FLATTEN NOT CONFIRMED" if _frame_incomplete else ""),
                    },
                )

            log.warning(
                "kill.engaged",
                reason=reason,
                orders_canceled=canceled,
                positions_closed=closed,
                retries=retries,
            )
            result = {
                "orders_canceled": canceled,
                "positions_closed": closed,
                "retries": retries,
                # P.91 Batch 5 review — how many of OUR rows the switch was
                # trying to flatten. `own_rows > 0 and positions_closed == 0`
                # is a kill that engaged but did NOT flatten; the API surfaces
                # that instead of reporting an unqualified success.
                "own_rows": (0 if own_rows is None else len(own_rows)),
                # True when the count above is NOT trustworthy.
                "own_book_read_failed": bool(self._own_book_read_failed),
                # P.91 Batch 7 review — rows whose close could not be
                # CONFIRMED (broker never reported a fill, or the verify
                # read itself failed → None). The API turns this into the
                # operator-facing `complete` flag; `positions_closed`
                # alone counts submissions, not confirmations.
                "unverified": unverified,
                # P.100 P0.2 — the honest breakdown behind `unverified`.
                # A timed-out close is deliberately NOT retried, so these
                # are positions whose state at the broker is UNKNOWN.
                "timeouts": timeouts,
                "cancel_timeouts": cancel_timeouts,
                "not_attempted": not_attempted,
                "budget_expired": budget_expired,
                # P.100 P0.3 — True when the OPEN-book read could not be
                # scoped to one mode, so the flatten acted on every book.
                "own_book_unscoped": bool(self._own_book_unscoped),
                # P.100 review S01 — the broker's circuit breaker refused
                # closes the budget could not wait out.
                "breaker_open": breaker_open,
                # P.100 review S00 — unfilled entry orders of this install
                # cancelled outside the per-row pass (included in
                # `orders_canceled`).
                "residual_entries_canceled": residual_entries_canceled,
                # P.100 review U1 — an operator re-press re-attempting an
                # incomplete flatten; timed-out closes were not re-sent.
                "retry": retrying,
                "skipped_prior_timeouts": skipped_prior_timeouts,
                # P.100 verification — closes already in flight that were not
                # re-sent, rows closed from a recovered fill, PENDING_FILL
                # rows settled without a close, and symbols with an order the
                # book cannot see.
                "closes_in_flight_not_resent": guarded_unverified,
                # P.101 review 18 — the part of that count that is a close
                # really in flight (the note names only these).
                "closes_in_flight_held_back": in_flight_held_back,
                # P.101 review 19 — rows held back only because the stored
                # close guards could not be read (no close known to exist).
                "closes_not_sent_guards_unread": guards_unread_not_sent,
                "closes_recovered": guarded_finished,
                "closed_elsewhere": closed_elsewhere,
                "pending_entries_settled": pending_settled,
                "pending_entries_unverified": pending_unverified,
                "pending_entries_breaker_refused": len(_breaker_refused_keys),
                # P.101 review 13 — entries whose rest may still fill (included
                # in `unverified`).
                "pending_entries_rest_working": len(self._entry_rest_working),
                # P.101 review 19 — of those, entries whose latest read failed
                # (what they filled is unknown too).
                "pending_entries_rest_working_unread": len(
                    set(self._entry_rest_working) & set(self._entry_unread)
                ),
                # P.101 review 20 — of those, the entries whose trade this
                # kill did not close (legs unreadable, a failed close, held
                # back, not reached): their position may still be open.
                "pending_entries_rest_working_unread_not_closed_by_kill": len([
                    k for k in set(self._entry_rest_working) & set(self._entry_unread)
                    if not self._row_closed_by_kill(k)
                ]),
                # P.101 review 14 — entries that filled more than the kill's
                # close for their row covered: shares the kill did not close
                # (and never sells blind). Included in `unverified`.
                "pending_entries_rest_filled": len(self._entry_rest_filled),
                "pending_entries_rest_filled_shares": int(
                    sum(self._entry_rest_filled.values())
                ),
                # P.101 review 15 — unfilled entry orders of this install the
                # residual sweep could not cancel (included in `unverified`).
                "residual_entries_uncancelled": residual_uncancelled,
                # P.101 review 16 — this install's partly filled entry orders
                # of no open row (left working), entries whose residual cancel
                # was refused as ended that had filled (positions no row
                # holds), and 1 when the open-order list could not be read
                # (all included in `unverified`); and how many unconfirmed
                # items are only an entry order that may still fill.
                "residual_entries_partially_filled": residual_partial,
                "residual_entries_filled_unowned": residual_filled,
                "open_orders_unread": open_orders_unread,
                "unverified_entries_only": entries_only_unverified,
                # P.101 review 17 — residual entries whose state a read after
                # the cancel could not confirm, and closed trades whose entry
                # could not be read (both included in `unverified`); open
                # trades' unfilled entries that read working and were not
                # confirmed cancelled (included in `pending_entries_unverified`).
                "residual_entries_unread": residual_unread,
                "entry_fills_unread": entry_fills_unread,
                # P.101 review 18 — trades closed outside the kill whose entry
                # filled past what the trade recorded: those shares may still be
                # held (included in `unverified`).
                "closed_elsewhere_fills_unconfirmed": len(self._elsewhere_extra),
                "closed_elsewhere_fills_unconfirmed_shares": int(
                    sum(self._elsewhere_extra.values())
                ),
                "pending_entries_unfilled_uncancelled": pending_unfilled_uncancelled,
                "partial_fills_unverified": partial_unverified,
                # P.101 review 5 — rows whose bracket legs had already sold
                # everything (no close needed), and rows whose legs could not
                # be counted (no close sent; included in `unverified`).
                "closed_by_legs": len(self._legs_closed),
                "legs_unsettled": len(self._legs_unsettled),
                "untracked_symbols": untracked_symbols,
                # P.101 review 9 — 1 when the stored untracked-order records
                # could not be read, so a position the book cannot see may
                # exist (included in `unverified`).
                "guards_unread_unverified": guards_unread_unverified,
                "kill_persisted": bool(self._kill_persisted),
            }
            await self._audit_incomplete(reason, result)
            return result
        finally:
            self._engaging = False
            if not _outcome_published and self.broadcaster is not None:
                # The flatten raised or was cancelled before it reported.
                # Without this, the "positions are being closed" toast
                # stays up although nothing is closing them any more.
                with contextlib.suppress(Exception):
                    self.broadcaster.publish(
                        "HEALTH",
                        {
                            "event": "KILL_SWITCH",
                            "reason": self._kill_reason or reason,
                            "retry": retrying,
                            "interrupted": True,
                            "unverified": None,
                            "complete": False,
                            "ts": datetime.now(UTC).isoformat(),
                        },
                    )

    async def reset(self) -> None:
        """Lift the kill (admin-only; requires explicit human action).

        P.101 review 20 — `_reset_stored_kill_unchanged` is True after a
        reset that lifted the in-memory kill but could not read or update the
        stored kill row (it was left as it is): a kill stored there for this
        mode comes back at the next relaunch or engine rebuild in this mode.
        The Start endpoint says so in its audit row."""
        self._reset_stored_kill_unchanged = False
        if not self._killed:
            return
        if self._engaging:
            # P.100 verification V13 — lifting the kill while its flatten is
            # still running let the engine resume entries while closes and
            # free-the-symbol cancels kept going against positions it had
            # just opened.
            log.warning("kill.reset_refused_flatten_in_progress")
            return
        self._killed = False
        self._kill_persisted = False
        self._row_outcomes = {}
        self._entry_rest_working = {}
        self._entry_rest_seen = {}
        self._rest_rows = {}
        self._row_close_base = {}
        self._entry_rest_filled = {}
        self._row_close_rows = {}
        self._entry_unread = {}
        self._elsewhere_extra = {}
        self._legacy_close_all_timed_out = False
        if self.engine_state_repo is not None:
            # P.100 review S04 — a kill engaged in LIVE is only ever lifted by
            # an action taken IN LIVE. Pressing Start in DEMO or PAPER clears
            # that engine's own in-memory kill and leaves a LIVE-stamped row
            # alone, so switching back to LIVE still finds the engine killed.
            # A read failure outside LIVE preserves the row the same way.
            # (A switch built with no mode is a legacy/test construction —
            # every production site passes one — and keeps the old write.)
            if self.mode and self.mode != "LIVE":
                try:
                    row = await self.engine_state_repo.get("kill_paused")
                except Exception as e:  # noqa: BLE001
                    log.warning(
                        "kill.reset_preserved_row_unreadable",
                        mode=self.mode,
                        err=str(e),
                    )
                    self._reset_stored_kill_unchanged = True
                    log.info("kill.reset")
                    return
                # P.101 review 19 — any other mode's stamp, not only LIVE's:
                # a DEMO press on a PAPER-stamped row (or the reverse) wrote an
                # unkilled row and erased that mode's kill.
                _stamp = (
                    str(row.get("mode") or "").upper() if isinstance(row, dict) else ""
                )
                if (
                    isinstance(row, dict)
                    and row.get("killed")
                    and _stamp
                    and _stamp != str(self.mode).upper()
                ):
                    log.warning(
                        "kill.reset_preserved_live_kill"
                        if _stamp == "LIVE"
                        else "kill.reset_preserved_other_mode_kill",
                        mode=self.mode,
                        stamped=_stamp,
                        note=(
                            "a LIVE kill can only be lifted from LIVE mode"
                            if _stamp == "LIVE"
                            else "another mode's kill is lifted only from that mode"
                        ),
                    )
                    others = dict(row.get("other_modes") or {})
                    if self.mode in others:
                        others.pop(self.mode, None)
                        _kept = {k: v for k, v in row.items() if k != "other_modes"}
                        if others:
                            _kept["other_modes"] = others
                        try:
                            await self.engine_state_repo.set("kill_paused", _kept)
                        except Exception as e:  # noqa: BLE001
                            log.warning("kill.reset_persist_err", err=str(e))
                            self._reset_stored_kill_unchanged = True
                    log.info("kill.reset")
                    return
            new_row: dict = {
                "killed": False,
                "ts": datetime.now(UTC).isoformat(),
                "mode": self.mode,
            }
            if self.mode:
                # P.100 verification V08 — lifting LIVE must not erase another
                # mode's kill that rode along on the LIVE row.
                # P.101 review 19 — nor lifting DEMO or PAPER on its own row.
                if self.mode == "LIVE":
                    try:
                        cur = await self.engine_state_repo.get("kill_paused")
                    except Exception as e:  # noqa: BLE001
                        # P.101 review 20 — the row could not be read, so it is
                        # not rewritten: another mode's kill on it (its stamp or
                        # a rider) is kept, and LIVE's own saved kill stays until
                        # a Start whose read succeeds (a relaunch or restart in
                        # LIVE restores it). Round 19 wrote {killed: False, mode:
                        # LIVE} over it and erased that mode's kill.
                        log.warning(
                            "kill.reset_preserved_row_unreadable",
                            mode=self.mode,
                            err=str(e),
                        )
                        self._reset_stored_kill_unchanged = True
                        log.info("kill.reset")
                        return
                    _cstamp = (
                        str(cur.get("mode") or "").upper()
                        if isinstance(cur, dict) else ""
                    )
                    if (
                        isinstance(cur, dict) and cur.get("killed")
                        and _cstamp and _cstamp != "LIVE"
                    ):
                        # P.101 review 19 — another mode's kill is the stamp
                        # (LIVE's own kill rode along, or was already lifted):
                        # remove only LIVE's rider.
                        _others = dict(cur.get("other_modes") or {})
                        _others.pop("LIVE", None)
                        _kept = {k: v for k, v in cur.items() if k != "other_modes"}
                        if _others:
                            _kept["other_modes"] = _others
                        try:
                            await self.engine_state_repo.set("kill_paused", _kept)
                        except Exception as e:  # noqa: BLE001
                            log.warning("kill.reset_persist_err", err=str(e))
                            self._reset_stored_kill_unchanged = True
                        log.info("kill.reset")
                        return
                else:
                    cur = row
                others = dict((cur or {}).get("other_modes") or {}) if isinstance(cur, dict) else {}
                others.pop(self.mode, None)
                if others:
                    m, entry = sorted(
                        others.items(), key=lambda kv: str((kv[1] or {}).get("ts") or "")
                    )[-1]
                    rest = {k: v for k, v in others.items() if k != m}
                    new_row = {
                        "killed": True,
                        "reason": (entry or {}).get("reason"),
                        "ts": (entry or {}).get("ts"),
                        "mode": m,
                    }
                    if rest:
                        new_row["other_modes"] = rest
            try:
                await self.engine_state_repo.set("kill_paused", new_row)
            except Exception as e:
                log.warning("kill.reset_persist_err", err=str(e))
                self._reset_stored_kill_unchanged = True
        log.info("kill.reset")
