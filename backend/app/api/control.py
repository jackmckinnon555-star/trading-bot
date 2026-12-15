"""Engine control endpoints (P.22.E1).

  POST /api/control/kill     → engage kill switch (cancel orders + flat all)
  POST /api/control/pause    → stop opening new positions; exits keep firing
  POST /api/control/resume   → unset paused
  POST /api/control/start    → clear killed + resume (full restart of trading)
  POST /api/control/shutdown → quit the whole app (P.78.A2; confirm-gated)

Up to now these were referenced from the frontend (KILL button etc.) but
never actually defined server-side, so the buttons were silently no-ops
behind the swallowed-fetch catch. P.22.E1 wires them properly.
"""
from __future__ import annotations

import contextlib
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/control", tags=["control"])
log = structlog.get_logger("api.control")


def _orchestrator(request: Request):
    return getattr(request.app.state, "orchestrator", None)


def _kill_switch(request: Request):
    return getattr(request.app.state, "kill_switch", None)


def _flatten_starter(reason: Any) -> str:
    """P.101 review 6 — who started the flatten that is still running. A
    press during a flatten the daily-loss breaker or the drawdown throttle
    started used to be told it came from an earlier press."""
    r = str(reason or "").lower()
    if "operator" in r or r == "manual":
        return "an earlier KILL press"
    if "drawdown" in r:
        return "the drawdown throttle"
    if "daily_loss" in r:
        return "the daily-loss breaker"
    if r:
        return "an automated safety check"
    return "an earlier KILL press or a safety check"


def _rest_filled_clause(counts: dict) -> str:
    """P.101 review 14 — shares an entry order filled beyond what the
    kill closed for its trade. The kill does not sell them blind.

    P.101 review 15 — 'filled', not 'bought' (a short entry sells), and
    'entry orders' when more than one entry did.

    P.101 review 16 — measured against the close the kill sent for the
    trade ('beyond what the kill's close covered'), not 'after the kill
    settled it': the shares are known only once that close went out.

    P.101 review 17 — 'beyond what was closed for its trade': the trade's
    own legs, or another path, may have closed it (the kill then sent no
    close); and the share count and the entry count agree in number."""
    n = _count(counts, "pending_entries_rest_filled_shares")
    rows = _count(counts, "pending_entries_rest_filled")
    verb = "were" if n != 1 else "was"
    share = "shares" if n != 1 else "share"
    if n > 0 and rows > 1:
        return (
            f"; {n} {share} that {rows} entry orders filled beyond what was "
            f"closed for their trades {verb} not closed by the kill"
        )
    if n > 0:
        return (
            f"; {n} {share} that an entry order filled beyond what was closed "
            f"for its trade {verb} not closed by the kill"
        )
    if rows > 1:
        return (
            "; entry orders filled more shares than were closed for their "
            "trades, and the kill did not close them"
        )
    if rows:
        return (
            "; an entry order filled more shares than were closed for its "
            "trade, and the kill did not close them"
        )
    return ""


def _elsewhere_clause(counts: dict) -> str:
    """P.101 review 18 — shares an entry order filled past what its trade
    recorded, when the trade was closed outside the kill (the app's exit
    logic, its bracket legs, the reconciler). That close may have covered
    them (a bracket leg covers the whole entry), so they MAY still be held:
    saying 'not closed by the kill' sent the operator to sell shares that
    might not be there."""
    n = _count(counts, "closed_elsewhere_fills_unconfirmed_shares")
    rows = _count(counts, "closed_elsewhere_fills_unconfirmed")
    share = "shares" if n != 1 else "share"
    if n > 0 and rows > 1:
        return (
            f"; {n} {share} that {rows} entry orders filled beyond what their "
            f"trades recorded may still be held: those trades were closed "
            "outside the kill, which did not sell them (check your broker's "
            "positions before selling anything)"
        )
    if n > 0:
        return (
            f"; {n} {share} that an entry order filled beyond what its trade "
            "recorded may still be held: the trade was closed outside the "
            f"kill, which did not sell {'them' if n != 1 else 'it'} (check your "
            "broker's positions before selling anything)"
        )
    if rows > 1:
        return (
            "; entry orders filled more shares than their trades recorded, "
            "and those trades were closed outside the kill: the shares may "
            "still be held (check your broker's positions before selling "
            "anything)"
        )
    if rows:
        return (
            "; an entry order filled more shares than its trade recorded, and "
            "the trade was closed outside the kill: the shares may still be "
            "held (check your broker's positions before selling anything)"
        )
    return ""


def _breaker_refused_clause(counts: dict) -> str:
    """P.101 review 12 — an entry order the breaker kept from being
    cancelled may still fill. P.101 review 18 — by its count."""
    b = _count(counts, "pending_entries_breaker_refused")
    if b > 1:
        return (
            f"; {b} entry orders may not have been cancelled while the broker's "
            "circuit breaker was refusing calls, so they may still fill (check "
            "the open orders at your broker)"
        )
    if b:
        return (
            "; an entry order may not have been cancelled while the broker's "
            "circuit breaker was refusing calls, so it may still fill (check "
            "the open orders at your broker)"
        )
    return ""


def _rest_working_clause(counts: dict) -> str:
    """P.101 review 13/14 — the rest of a partly filled entry. P.101
    review 18 — by its count. P.101 review 19 — and, for those whose latest
    read failed, that what they filled is unknown too. P.101 review 20 —
    and, for an unread one whose trade the kill did not close (legs
    unreadable, a failed close, held back, not reached), that its position
    may still be open: there is no close for its shares to be 'past'."""
    w = _count(counts, "pending_entries_rest_working")
    u = min(_count(counts, "pending_entries_rest_working_unread"), w)
    n = min(
        _count(counts, "pending_entries_rest_working_unread_not_closed_by_kill"), u
    )
    c = u - n
    if w > 1:
        out = (
            f"; parts of {w} entry orders may still be working at the broker "
            "and could fill (check the open orders at your broker)"
        )
        if c > 1:
            out += (
                f"; {c} of them could not be read, so shares they filled past "
                "what was closed are unknown (check your broker's positions)"
            )
        elif c:
            out += (
                "; one of them could not be read, so shares it filled past "
                "what was closed are unknown (check your broker's positions)"
            )
        if n > 1:
            out += (
                f"; {n} {'others' if c else 'of them'} could not be read and "
                "the kill did not close their trades, so what they filled is "
                "unknown and their positions may still be open (check your "
                "broker's positions)"
            )
        elif n:
            out += (
                f"; {'another' if c else 'one of them'} could not be read and "
                "the kill did not close its trade, so what it filled is unknown "
                "and its position may still be open (check your broker's "
                "positions)"
            )
        return out
    if w:
        if n:
            return (
                "; part of an entry order may still be working at the broker and "
                "could fill, and it could not be read, so what it filled is "
                "unknown; the kill did not close its trade, so its position may "
                "still be open (check your broker's positions and open orders)"
            )
        if u:
            return (
                "; part of an entry order may still be working at the broker and "
                "could fill, and it could not be read, so shares it filled past "
                "what was closed are unknown (check your broker's positions and "
                "open orders)"
            )
        return (
            "; part of an entry order may still be working at the broker and "
            "could fill (check the open orders at your broker)"
        )
    return ""


def _guards_unread_clause(counts: dict) -> str:
    """P.101 review 19 — trades the kill sent no close for because the
    stored record of closes already sent could not be read. Round 18 named
    them 'a close already in flight ... may still land', and no close
    existed."""
    g = _count(counts, "closes_not_sent_guards_unread")
    if g > 1:
        return (
            f"; no close was sent for {g} trades because the saved record of "
            "closes already sent could not be read (their positions may still "
            "be open)"
        )
    if g:
        return (
            "; no close was sent for a trade because the saved record of closes "
            "already sent could not be read (its position may still be open)"
        )
    return ""


def _held_back_clause(counts: dict) -> str:
    """P.101 review 17 — timed-out closes are named only when a press held
    one back. P.101 review 18 — so are closes the executor (or the app
    before a restart) already had in flight, which a press never re-sends
    either; naming only this switch's own timed-out closes dropped the
    warning that a close may still land."""
    # Only closes really in flight: a row whose re-read failed had no close
    # sent at all, and 'it may still land' would reassure about nothing.
    skipped = _count(counts, "skipped_prior_timeouts")
    in_flight = _count(counts, "closes_in_flight_held_back")
    parts: list[str] = []
    if skipped:
        parts.append(
            "closes that timed out earlier were NOT re-sent (they may have "
            "landed)"
        )
    if in_flight > 1:
        parts.append(
            f"closes already in flight for {in_flight} trades were NOT sent "
            "again (they may still land)"
        )
    elif in_flight:
        parts.append(
            "a close already in flight for a trade was NOT sent again (it may "
            "still land)"
        )
    if counts.get("retry"):
        return "; this press re-attempted the flatten" + "".join(
            ", and " + p for p in parts
        )
    return "".join("; " + p for p in parts)


def _count(counts: dict, key: str) -> int:
    try:
        return int(counts.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _entries_only(counts: dict, unverified) -> bool:
    """P.101 review 16 — every unconfirmed item is only an entry order of
    this install that may still fill: no position close is unconfirmed."""
    n = _count(counts, "unverified_entries_only")
    return isinstance(unverified, int) and not isinstance(unverified, bool) and 0 < unverified <= n


def _uncancelled_clause(counts: dict) -> str:
    """P.101 review 15 — unfilled entry orders of this install with no open
    trade that the kill could not cancel. P.101 review 17 — counted, and 'not
    confirmed cancelled': a cancel the broker accepted that left the order
    working (pending_cancel) is counted here too."""
    u = _count(counts, "residual_entries_uncancelled")
    if u > 1:
        return (
            f"; {u} unfilled entry orders of this install were not confirmed "
            "cancelled and may still fill (check the open orders at your broker)"
        )
    if u:
        return (
            "; an unfilled entry order of this install was not confirmed "
            "cancelled and may still fill (check the open orders at your broker)"
        )
    return ""


def _entry_read_clauses(counts: dict) -> str:
    """P.101 review 17 — open trades' unfilled entry orders that still work
    and were not confirmed cancelled; entry orders of no open trade whose
    state after the cancel could not be read; closed trades whose entry
    order could not be read."""
    out = ""
    w = _count(counts, "pending_entries_unfilled_uncancelled")
    if w > 1:
        out += (
            f"; {w} unfilled entry orders of open trades were not confirmed "
            "cancelled and may still fill (check the open orders at your broker)"
        )
    elif w:
        out += (
            "; an unfilled entry order of an open trade was not confirmed "
            "cancelled and may still fill (check the open orders at your broker)"
        )
    # P.101 review 18 — also one whose cancel failed, timed out or was never
    # sent, and that could not be read.
    r = _count(counts, "residual_entries_unread")
    if r > 1:
        out += (
            f"; {r} entry orders of this install with no open trade were not "
            "confirmed cancelled and could not be read: they may have filled "
            "(a position no trade holds) or may still fill (check your broker's "
            "positions and open orders)"
        )
    elif r:
        out += (
            "; an entry order of this install with no open trade was not "
            "confirmed cancelled and could not be read: it may have filled (a "
            "position no trade holds) or may still fill (check your broker's "
            "positions and open orders)"
        )
    e = _count(counts, "entry_fills_unread")
    if e > 1:
        out += (
            f"; the entry orders of {e} closed trades could not be read, so "
            "shares they filled past what was closed are unknown (check your "
            "broker's positions)"
        )
    elif e:
        out += (
            "; the entry order of a closed trade could not be read, so shares "
            "it filled past what was closed are unknown (check your broker's "
            "positions)"
        )
    return out


def _residual_clauses(counts: dict) -> str:
    """P.101 review 16 — this install's entry orders of no open trade: a
    partly filled one left working, one that filled before the kill could
    cancel it, and an open-order list that could not be read."""
    out = ""
    # P.101 review 19 — not 'left working': round 18 also counts one whose
    # cancel did not end it, or last read working before a read failed.
    p = _count(counts, "residual_entries_partially_filled")
    if p > 1:
        out += (
            f"; {p} partly filled entry orders of this install with no open "
            "trade may still be working: their rest may still fill, and what "
            "they filled is held by no trade (check your broker's positions "
            "and open orders)"
        )
    elif p:
        out += (
            "; a partly filled entry order of this install with no open trade "
            "may still be working: its rest may still fill, and what it filled "
            "is held by no trade (check your broker's positions and open "
            "orders)"
        )
    f = _count(counts, "residual_entries_filled_unowned")
    if f > 1:
        out += (
            f"; {f} entry orders of this install filled before the kill could "
            "cancel them and have no open trade, so the kill did not close "
            "them (check your broker's positions)"
        )
    elif f:
        out += (
            "; an entry order of this install filled before the kill could "
            "cancel it and has no open trade, so the kill did not close it "
            "(check your broker's positions)"
        )
    if counts.get("open_orders_unread"):
        out += (
            "; the open-order list could not be read, so an entry order of "
            "this install may still be working (check the open orders at "
            "your broker)"
        )
    return out


async def _persist_paused(request: Request, paused: bool) -> None:
    """P.90 B1 — operator pause state survives a restart. Before this,
    `orchestrator.paused` was purely in-memory, so the 2h keep-alive
    relaunch silently resumed a deliberately-paused bot."""
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        return
    with contextlib.suppress(Exception):
        await repo.set("operator_paused", {"paused": bool(paused)})


@router.post("/kill")
async def kill(request: Request) -> dict[str, Any]:
    ks = _kill_switch(request)
    orch = _orchestrator(request)
    if ks is None:
        # P.103 round 22 — say what to do: with no kill switch the engine is
        # not running (for example after a failed rebuild).
        # P.103 round 23 (surfaces#1) — but during every normal Restart or
        # mode switch there is briefly no kill switch too, and that is not
        # "the engine is not running, relaunch": the new one is on its way.
        _st = request.app.state
        _rebuilding = bool(getattr(_st, "soft_restart_in_progress", False))
        with contextlib.suppress(TypeError, ValueError):
            _rebuilding = _rebuilding or int(
                getattr(_st, "mode_switch_in_progress", 0) or 0
            ) > 0
        raise HTTPException(
            status_code=503,
            detail=(
                "kill_switch not wired: a Restart or mode switch is rebuilding "
                "the engine. Press KILL again in a few seconds; if this repeats, "
                "relaunch the app, or close positions at your broker."
                if _rebuilding
                else "kill_switch not wired: the engine is not running (for "
                "example after a failed rebuild). Relaunch the app, or close "
                "positions at your broker."
            ),
        )
    try:
        # P.91 Batch 5 review — KEEP the counts. Discarding them and always
        # answering {"status":"killed"} meant a kill that cancelled nothing
        # and closed nothing was reported to the operator as complete, while
        # the pause below stopped anything from managing the positions that
        # survived. The honest answer is the one the switch actually
        # returned.
        # P.100 review (unverified U1) — an operator re-press of KILL on an
        # engaged switch RE-ATTEMPTS an incomplete flatten (timed-out closes
        # are never re-sent). Automated callers keep the plain no-op.
        _kwargs: dict[str, Any] = {"reason": "operator_kill_via_ui"}
        try:
            import inspect as _inspect

            if "retry_incomplete" in _inspect.signature(ks.engage).parameters:
                _kwargs["retry_incomplete"] = True
        except (TypeError, ValueError):
            pass
        counts = await ks.engage(**_kwargs) or {}
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"kill_switch.engage failed: {e}"
        )
    # P.103 round 25 (API-3) — whether the engine was actually paused. With
    # no orchestrator (the rebuild window round 23 opened so a KILL still
    # engages) there is nothing to pause, and the response used to claim it
    # was paused anyway.
    _paused_now = False
    if orch is not None:
        # Pause future ticks too so we don't keep emitting against a flat
        # account.
        await orch.pause()
        await _persist_paused(request, True)
        _paused_now = True
    # P.46.B.3 — persistent audit row so LIVE DECISIONS shows manual
    # operator kill engagements (the cascade from the breaker already
    # has audit; this covers the explicit UI button path).
    audit_logger = getattr(request.app.state, "audit_logger", None)
    if audit_logger is not None:
        with contextlib.suppress(Exception):
            await audit_logger.record(
                action="KILL_SWITCH_ENGAGED_API",
                user="operator",
                payload={"reason": "operator_kill_via_ui", **counts},
            )
    _cancelled = int(counts.get("orders_canceled", 0) or 0)
    _closed = int(counts.get("positions_closed", 0) or 0)
    _rows = counts.get("own_rows")
    _unverified = counts.get("unverified")
    # P.91 Batch 7 review — the switch now reports how many of its closes it
    # could not CONFIRM at the broker (`unverified`); that is the honest
    # basis for `complete`. The Batch-5 heuristic below only caught the
    # all-or-nothing case: with 3 own rows and 1 closed it still answered
    # "complete", so a PARTIAL flatten read as a clean kill. `unverified is
    # None` means the verify itself could not run — also not complete.
    # P.91 Batch 7 second-pass review — a kill whose OPEN-book read FAILED
    # knows nothing about what it was supposed to close, so `own_rows: 0` is
    # not evidence of an empty book. Never let that read as complete.
    _in_progress = bool(counts.get("in_progress"))
    if counts.get("already_engaged"):
        # A re-press did not re-attempt the flatten; its zeros are "nothing
        # done now", not "nothing left to do".
        _complete = False
    elif counts.get("own_book_read_failed"):
        _complete = False
    elif isinstance(_unverified, int):
        _complete = _unverified == 0
    elif "unverified" in counts:  # explicitly None → could not verify
        _complete = not (isinstance(_rows, int) and _rows > 0)
    else:  # legacy switch without the field
        _complete = not (isinstance(_rows, int) and _rows > 0 and _closed == 0)
    # P.100 P0.2 — a kill that engaged but could not be proven flat is a
    # CRITICAL event in its own right. The response below tells whoever
    # pressed the button; this row tells the alert channel, the incident
    # ledger and LIVE DECISIONS.
    # P.100 review (unverified U2) — NOT for a press that landed while the
    # first flatten is still running: that flatten writes its own verdict,
    # and this one would page the operator with a false "incomplete".
    if (
        not _complete
        and not _in_progress
        and not counts.get("incomplete_audited")
        and audit_logger is not None
    ):
        with contextlib.suppress(Exception):
            await audit_logger.record(
                action="KILL_SWITCH_INCOMPLETE",
                user="operator",
                payload={"reason": "operator_kill_via_ui", **counts},
            )
    return {
        "status": "killed",
        # P.100 verification V13 — the switch's real state, not a literal.
        "killed": bool(getattr(ks, "killed", True)),
        "paused": _paused_now,
        "orders_canceled": _cancelled,
        "positions_closed": _closed,
        "unverified": _unverified,
        "complete": _complete,
        "in_progress": _in_progress,
        "retry": bool(counts.get("retry")),
        "note": (
            None
            if _complete
            else (
                "The kill is engaged and the engine is paused, but "
                + (
                    f"a flatten started by {_flatten_starter(counts.get('engaged_by'))} "
                    "is still running — its result will follow"
                    if _in_progress
                    else "it was ALREADY engaged, so this press did not re-attempt "
                    "the flatten"
                    if counts.get("already_engaged")
                    else "this install's open-trade record could not be read, "
                    "so what it was supposed to close is unknown"
                    if counts.get("own_book_read_failed")
                    else "the broker's circuit breaker was refusing orders, so "
                    "some closes never went out"
                    if counts.get("breaker_open")
                    else "an order the book cannot see yet may be a live position on "
                    + ", ".join(counts.get("untracked_symbols") or [])
                    if counts.get("untracked_symbols")
                    # P.101 review 9 — the saved record of such orders could
                    # not be read, so the kill cannot know whether one exists.
                    else "the saved record of orders the book cannot see could not "
                    "be read, so a live position this kill could not close may exist"
                    if counts.get("guards_unread_unverified")
                    # P.101 review 16 — every unconfirmed item is an entry order
                    # that may still fill; no position close is unconfirmed.
                    else "not every entry order of this install was confirmed "
                    "ended (no position close is unconfirmed)"
                    if _entries_only(counts, _unverified)
                    else "the broker did not confirm every position closed"
                )
                # P.101 review 12 — an entry order the breaker kept from
                # being cancelled is not a refused close: it may still fill.
                + _breaker_refused_clause(counts)
                # P.101 review 13 — the rest of a partly filled entry.
                # P.101 review 14 — the app has no OPEN ORDERS panel.
                + _rest_working_clause(counts)
                # P.101 review 15 — an unfilled entry of this install the
                # residual sweep could not cancel (P.101 review 17: counted,
                # and 'not confirmed cancelled').
                + _uncancelled_clause(counts)
                + _residual_clauses(counts)
                + _entry_read_clauses(counts)
                + _rest_filled_clause(counts)
                + _elsewhere_clause(counts)
                # P.101 review 19 — no close sent (guards unreadable).
                + _guards_unread_clause(counts)
                # P.101 review 17 — timed-out closes are named only when this
                # press held one back; every re-press added the clause, and it
                # contradicted an entries-only lead.
                + _held_back_clause(counts)
                + (
                    f" ({_unverified} unconfirmed)"
                    if isinstance(_unverified, int) and _unverified > 0
                    else ""
                )
                + " — check OPEN POSITIONS and your broker before assuming "
                "you are flat."
            )
        ),
    }


@router.post("/pause")
async def pause(request: Request) -> dict[str, Any]:
    orch = _orchestrator(request)
    if orch is None:
        raise HTTPException(status_code=503, detail="orchestrator not wired")
    await orch.pause()
    await _persist_paused(request, True)
    return {"status": "paused", "paused": True}


@router.post("/resume")
async def resume(request: Request) -> dict[str, Any]:
    orch = _orchestrator(request)
    if orch is None:
        raise HTTPException(status_code=503, detail="orchestrator not wired")
    await orch.resume()
    await _persist_paused(request, False)
    return {"status": "running", "paused": False}


@router.post("/start")
async def start(request: Request) -> dict[str, Any]:
    """Resume from a killed state. Clears the kill_switch's killed flag,
    starts the orchestrator if it isn't already running, and unpauses."""
    orch = _orchestrator(request)
    ks = _kill_switch(request)
    if orch is None:
        raise HTTPException(status_code=503, detail="orchestrator not wired")
    was_killed = bool(getattr(ks, "killed", False)) if ks is not None else False
    if ks is not None:
        # P.72 — `KillSwitch.killed` is a read-only property; the old
        # `ks.killed = False` poke raised AttributeError on every real
        # KillSwitch (swallowed below), so /start reported killed:false
        # while the switch stayed engaged and ticks kept early-exiting.
        # reset() is the public clearer and also persists to engine_state.
        try:
            await ks.reset()
        except Exception:
            # P.46.B.2 — log + suppress; the honest `killed` value in the
            # response below still tells the operator whether it worked.
            log.exception("control.unkill_failed")
    if not getattr(orch, "running", False):
        try:
            await orch.start()
        except Exception as e:
            raise HTTPException(
                status_code=500, detail=f"orchestrator.start failed: {e}"
            )
    await orch.resume()
    # P.105 review — clearing the kill changes LIVE gate 7, and every OTHER
    # action that changes a gate drops these two caches. This one did not,
    # so the Go LIVE panel kept the gate red for up to 30 s (the lock's
    # report cache; a passing report re-reads the kill state on every call,
    # but a FAILING one is served as-is because a kill can only get
    # stricter) plus the readiness report's own ~10 s memo. The operator
    # pressed Start, nothing moved, and the button read as broken.
    _ll = getattr(request.app.state, "live_lock", None)
    if _ll is not None:
        with contextlib.suppress(Exception):
            _ll.invalidate()
    with contextlib.suppress(Exception):
        from app.modules.executor.live_readiness import invalidate_cache

        invalidate_cache()
    await _persist_paused(request, False)
    still_killed = bool(getattr(ks, "killed", False)) if ks is not None else False
    # P.72.R review — audit ONLY when a kill was actually cleared. The
    # p45.0 version audited on every successful /start, so a plain resume
    # (never killed) wrote a misleading "Kill switch cleared" row into the
    # compliance trail + LIVE DECISIONS.
    if was_killed and not still_killed:
        audit_logger = getattr(request.app.state, "audit_logger", None)
        # P.101 review 20 — the stored kill could not be read or updated and
        # was left as it is: say so (a kill stored there for this mode comes
        # back at the next relaunch or engine rebuild in this mode).
        _payload: dict[str, Any] = {"via": "control_start"}
        if getattr(ks, "_reset_stored_kill_unchanged", False) is True:
            _payload["stored_kill_row_unchanged"] = True
            _payload["mode"] = getattr(ks, "mode", None)
        if audit_logger is not None:
            with contextlib.suppress(Exception):
                await audit_logger.record(
                    action="KILL_SWITCH_CLEARED_API",
                    user="operator",
                    payload=_payload,
                )
    return {
        "status": "running",
        "killed": still_killed,
        "paused": False,
        "started": True,
    }


class ShutdownIn(BaseModel):
    """P.78.A2 — the confirm string is deliberately a WORD, not a boolean:
    a JSON body forces a CORS preflight on cross-origin requests, and a
    urlencoded drive-by POST fails validation with 422 — so the endpoint is
    strictly no easier to trigger than the existing /kill."""

    confirm: str = ""


@router.post("/shutdown")
async def shutdown(request: Request, body: ShutdownIn) -> dict[str, Any]:
    """P.78.A2 — quit TRA Trading from the dashboard (Settings → Quit).

    The standalone app window made this necessary: closing the window never
    stops the engine (it keeps running in the system tray), and tray-only
    quit is a discoverability gap. This mirrors the tray's semantics exactly
    — both flip the same uvicorn should_exit via app.shutdown — so a UI quit
    is a graceful lifespan shutdown, not a kill -9.

    503 when no shutdown handler is registered (headless/cloud boots own
    their own process lifecycle; we never pretend the app quit)."""
    if body.confirm != "QUIT":
        raise HTTPException(
            status_code=400,
            detail='shutdown requires {"confirm": "QUIT"}',
        )
    from app.shutdown import has_shutdown_handler, request_shutdown

    if not has_shutdown_handler():
        raise HTTPException(
            status_code=503,
            detail=(
                "no shutdown handler registered — this instance is managed "
                "externally (headless/cloud); stop it from its own host"
            ),
        )
    # Audit BEFORE triggering (same posture as /kill): once should_exit is
    # set the lifespan teardown races this handler, so the row must already
    # be durably written when the server starts draining. The handler-
    # presence check above keeps a 503 from leaving a misleading row.
    audit_logger = getattr(request.app.state, "audit_logger", None)
    if audit_logger is not None:
        with contextlib.suppress(Exception):
            await audit_logger.record(
                action="APP_SHUTDOWN_VIA_UI",
                user="operator",
                payload={"via": "settings_quit"},
            )
    if not request_shutdown():
        # Handler vanished/raised between the check and the trigger — near
        # impossible (it's a setattr), but never claim the app quit.
        raise HTTPException(
            status_code=503, detail="shutdown handler failed to run"
        )
    log.info("control.shutdown_via_ui")
    return {"status": "shutting_down", "ok": True}
