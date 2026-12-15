"""P.92 Part B — the critical-audit fan-out chain, extracted so the ONE
guarantee that matters is testable against the real code: the incident
ledger ingests best-effort, and the alert fan-out ALWAYS runs afterwards —
an ingest bug can never mute an alert (the durable audit write already
happened before the hook fires at all).

P.99 INC-5 — also the self-healing sweep: incidents whose condition has
cleared resolve themselves.
"""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import Any

import structlog

log = structlog.get_logger("ops.incident_ingest")


def make_critical_audit_fanout(
    *, state: Any, incident_repo: Any, alert_sink: Any
):
    """Build the `audit_logger.alert_hook` callable.

    Order inside the hook:
      1. best-effort ledger ingest (recovery actions auto-resolve their
         paired incident; critical actions upsert an occurrence and refresh
         the cached open count the health badge reads);
      2. the alert fan-out — unconditionally reached, even when step 1
         raised.
    """

    async def _critical_audit_fanout(action: str, payload: dict) -> None:
        from app.api.health import (
            is_critical_audit_action,
            is_critical_in_context,
        )

        # P.95 — DATA_FEED_DEGRADED is WARN-only globally (an overnight
        # or weekend blip is noise), but during a LIVE session it means
        # new entries have silently stopped with real money deployed.
        # Context may only ESCALATE, never de-escalate.
        def _alerts_now() -> bool:
            try:
                mode = getattr(
                    getattr(state, "settings", None), "mode", None
                )
                orch = getattr(state, "orchestrator", None)
                in_rth = None
                if orch is not None:
                    fn = getattr(orch, "_is_rth", None)
                    if callable(fn):
                        in_rth = bool(fn())
                return is_critical_in_context(
                    action, mode=mode, in_rth=in_rth
                )
            except Exception:  # noqa: BLE001 — never mute on a probe error
                return is_critical_audit_action(action)

        try:
            from app.db.repos.incident_repo import RECOVERY_PAIRS

            upper = str(action or "").upper()
            # P.103 round 25 (FE-2) — a feed "recovery" written because the
            # stream stopped being JUDGED (the 16:00 clock flip, or the
            # open's first 10 minutes) says nothing about the stream, and
            # the feed row renders it as "not judged". It must not close the
            # open "market data degraded" incident: that outage is still
            # open until a row says the stream delivered again.
            if upper == "DATA_FEED_RECOVERED" and isinstance(payload, dict) and (
                payload.get("stream_not_judged")
            ):
                log.info(
                    "incident.feed_recovery_not_judged_kept_open",
                    why=payload.get("stream_not_judged"),
                )
            elif upper in RECOVERY_PAIRS:
                # P.101 review 19 — the payload narrows a keyed recovery
                # (one loop's) to its own incident.
                try:
                    await incident_repo.auto_resolve(
                        recovery_action=action, payload=payload
                    )
                except TypeError:  # a repo double predating the kwarg
                    await incident_repo.auto_resolve(recovery_action=action)
                # P.92 diff review — the badge's cached count must reflect
                # the auto-resolution, not wait for the next ops tick.
                state.open_incidents = await incident_repo.open_count()
            elif is_critical_audit_action(action):
                fp = await incident_repo.upsert_occurrence(
                    action=action, payload=payload
                )
                state.open_incidents = await incident_repo.open_count()
                log.debug("incident.recorded", fingerprint=fp)
            elif upper in RECOVERY_PAIRS.values():
                # P.92 diff review (confirmed dead pair) — DATA_FEED_DEGRADED
                # is NOT a critical action, so without this branch its
                # incidents were never CREATED and the RECOVERED pairing
                # auto-resolved nothing, ever. Paired degraded actions are
                # ingested as WARN incidents (ledger memory, no alert).
                fp = await incident_repo.upsert_occurrence(
                    action=action, payload=payload, severity="WARN"
                )
                state.open_incidents = await incident_repo.open_count()
                log.debug("incident.recorded_warn", fingerprint=fp)
        except Exception as e:  # noqa: BLE001 — never block the alert path
            log.warning("incident.ingest_err", err=str(e))

        if _alerts_now():
            await alert_sink.critical_action(action, payload)

    return _critical_audit_fanout


# P.99 INC-5 — incident actions whose condition clears on its own. Everything
# else, PROCESS_RESTART_UNEXPECTED included, stays for the operator to resolve.
SELF_HEALING_ACTIONS = ("TRADE_CLOSE_FAILED", "RECONCILED_ORPHAN_READOPTED")


def _past_max_hold(row: Any, now_naive: datetime) -> bool:
    mh = getattr(row, "max_hold_seconds", None)
    et = getattr(row, "entry_time", None)
    if not mh or et is None:
        return False
    try:
        et_naive = et.replace(tzinfo=None) if getattr(et, "tzinfo", None) else et
        return (now_naive - et_naive).total_seconds() >= float(mh)
    except Exception:  # noqa: BLE001
        return False


async def sweep_self_healed(state: Any) -> int:
    """Resolve incidents whose condition has cleared; returns how many.

    Until P.99 an incident stayed OPEN until the operator resolved it, and the
    app had no button for that: both TRADE_CLOSE_FAILED incidents from
    2026-09-10 were still open days after the closes went through.

    TRADE_CLOSE_FAILED clears when its trade is no longer OPEN and no other
    OPEN trade of the same symbol and source is past its max hold (the
    incident is keyed by symbol, so a still-stuck sibling keeps it open).
    RECONCILED_ORPHAN_READOPTED clears when the re-adopted trade is no longer
    OPEN. Never raises."""
    repo = getattr(state, "incident_repo", None)
    trades = getattr(state, "trades_repo", None)
    # P.101 review 19 — incidents whose condition is read off the running
    # app, not the book: they close across a restart too.
    resolved_by_state = await _sweep_condition_healed(state, repo)
    if repo is None or trades is None:
        return resolved_by_state
    try:
        open_rows = list(await trades.list_open())
    except Exception as e:  # noqa: BLE001
        log.warning("incident.self_heal_book_read_err", err=str(e))
        return 0
    now_naive = datetime.now(UTC).replace(tzinfo=None)
    resolved = 0
    for action in SELF_HEALING_ACTIONS:
        try:
            incidents = await repo.open_by_action(action)
        except Exception as e:  # noqa: BLE001
            log.warning("incident.self_heal_read_err", action=action, err=str(e))
            continue
        for inc in incidents:
            try:
                payload = getattr(inc, "last_payload_json", None) or {}
                try:
                    tid = int(payload.get("trade_id"))
                except (TypeError, ValueError):
                    continue
                row = await trades.get(tid)
                if row is not None and getattr(row, "status", None) == "OPEN":
                    continue
                if action == "TRADE_CLOSE_FAILED":
                    symbol = payload.get("symbol") or getattr(row, "symbol", None)
                    source = getattr(row, "source", None)
                    if any(
                        getattr(t, "symbol", None) == symbol
                        and (source is None or getattr(t, "source", None) == source)
                        and _past_max_hold(t, now_naive)
                        for t in open_rows
                    ):
                        continue
                status = str(getattr(row, "status", None) or "gone").lower()
                note = f"auto-resolved: trade {tid} is {status}"
                if not await repo.auto_resolve_id(inc.id, note=note):
                    continue
                resolved += 1
                log.info(
                    "incident.self_healed",
                    incident_id=inc.id,
                    action=action,
                    trade_id=tid,
                )
                audit = getattr(state, "audit_logger", None)
                if audit is not None:
                    with contextlib.suppress(Exception):
                        await audit.record(
                            action="INCIDENT_AUTO_RESOLVED",
                            user="system",
                            payload={
                                "incident_id": inc.id,
                                "incident_action": action,
                                "trade_id": tid,
                                "note": note,
                            },
                        )
            except Exception as e:  # noqa: BLE001
                log.warning(
                    "incident.self_heal_err",
                    incident_id=getattr(inc, "id", None),
                    err=str(e),
                )
    if resolved:
        with contextlib.suppress(Exception):
            state.open_incidents = await repo.open_count()
    return resolved + resolved_by_state


def _naive_utc(ts: Any) -> datetime | None:
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts)
        except ValueError:
            return None
    if not isinstance(ts, datetime):
        return None
    return ts.astimezone(UTC).replace(tzinfo=None) if ts.tzinfo else ts


async def _sweep_condition_healed(state: Any, repo: Any) -> int:
    """P.101 review 19 — RECONCILER_DEGRADED closes once the reconciler
    has completed a pass that read the broker cleanly AFTER the incident's
    last occurrence. DATA_FEED_DEGRADED closes once the feed reads healthy
    during RTH (off hours no bar is expected, so a healthy read proves
    nothing). Their recovery audits live in memory (a streak, an edge), so an
    incident open at a restart stayed open forever. Never raises."""
    if repo is None:
        return 0
    now = datetime.now(UTC)
    resolved = 0
    checks: list[tuple[str, Any]] = []
    rec = getattr(state, "reconciler", None)
    ok_at = _naive_utc(getattr(rec, "last_pass_ok_at", None)) if rec is not None else None
    if ok_at is not None and not getattr(rec, "last_pass_error", None):
        checks.append(("RECONCILER_DEGRADED", ok_at))
    try:
        from app.api.health import compute_feed_health
        from app.modules.market_data.alpaca_client import AlpacaClient

        if AlpacaClient._in_rth(now):
            degraded, _age, _ds, _dp = compute_feed_health(state, now)
            # P.103 (C1) — on a real broker client, only once the websocket
            # stream has delivered a bar in THIS process. Right after a
            # relaunch the stream-only ages count from the boot, so a stream
            # that is still dead read healthy for up to 10 minutes and the
            # startup sweep closed the outage's incident as healed (a second
            # DATA_FEED_DEGRADED then paged for the same outage).
            _stream_ok = True
            if type(getattr(state, "alpaca", None)).__name__ == "AlpacaClient":
                _seen = getattr(
                    getattr(state, "market_data", None), "stream_bar_seen", None
                )
                if callable(_seen):
                    _stream_ok = bool(_seen())
            if (
                not degraded
                and _stream_ok
                and getattr(state, "alpaca", None) is not None
            ):
                checks.append(("DATA_FEED_DEGRADED", now.replace(tzinfo=None)))
    except Exception as e:  # noqa: BLE001
        log.warning("incident.self_heal_feed_read_err", err=str(e))
    for action, healthy_at in checks:
        try:
            incidents = await repo.open_by_action(action)
        except Exception as e:  # noqa: BLE001
            log.warning("incident.self_heal_read_err", action=action, err=str(e))
            continue
        for inc in incidents:
            try:
                last = _naive_utc(getattr(inc, "last_seen", None))
                if last is None or healthy_at <= last:
                    continue
                note = (
                    "auto-resolved: the reconciler read the broker cleanly since"
                    if action == "RECONCILER_DEGRADED"
                    else "auto-resolved: the market-data feed reads healthy in market hours"
                )
                if not await repo.auto_resolve_id(inc.id, note=note):
                    continue
                resolved += 1
                log.info("incident.self_healed", incident_id=inc.id, action=action)
                audit = getattr(state, "audit_logger", None)
                if audit is not None:
                    with contextlib.suppress(Exception):
                        await audit.record(
                            action="INCIDENT_AUTO_RESOLVED",
                            user="system",
                            payload={
                                "incident_id": inc.id,
                                "incident_action": action,
                                "note": note,
                            },
                        )
            except Exception as e:  # noqa: BLE001
                log.warning(
                    "incident.self_heal_err",
                    incident_id=getattr(inc, "id", None),
                    err=str(e),
                )
    resolved += await _sweep_dead_loops_healed(state, repo)
    if resolved:
        with contextlib.suppress(Exception):
            state.open_incidents = await repo.open_count()
    return resolved


async def _sweep_dead_loops_healed(state: Any, repo: Any) -> int:
    """P.101 review 20 (LOOPS19-4 / CLM19-LOOP-1) — LOOP_HEARTBEAT_DEAD
    closes once the loop its `key` names has beaten in THIS process after
    the incident's last occurrence. Its recovery audit is an in-memory edge
    (the watchdog's dead set starts empty at every boot), so an incident open
    at a relaunch - the natural fix for a dead loop - stayed open forever.
    A loop this process does not run, or whose only beat is the last
    process's, keeps its incident. Never raises."""
    hb = getattr(state, "heartbeat_repo", None)
    if repo is None or hb is None:
        return 0
    try:
        incidents = await repo.open_by_action("LOOP_HEARTBEAT_DEAD")
    except Exception as e:  # noqa: BLE001
        log.warning(
            "incident.self_heal_read_err", action="LOOP_HEARTBEAT_DEAD", err=str(e)
        )
        return 0
    if not incidents:
        return 0
    try:
        rows = {r.name: r for r in await hb.list_all()}
    except Exception as e:  # noqa: BLE001
        log.warning("incident.self_heal_heartbeat_read_err", err=str(e))
        return 0
    resolved = 0
    for inc in incidents:
        try:
            payload = getattr(inc, "last_payload_json", None) or {}
            name = str(payload.get("key") or payload.get("loop") or "")
            row = rows.get(name)
            sp = hb.spawned_at(name) if name else None
            last = _naive_utc(getattr(inc, "last_seen", None))
            if (
                row is None or sp is None or last is None
                or row.spawned is not True or not row.alive
            ):
                continue
            beat_unix = float(row.last_heartbeat_unix or 0.0)
            beat = datetime.fromtimestamp(beat_unix, UTC).replace(tzinfo=None)
            if beat_unix < sp or beat <= last:
                continue
            note = f"auto-resolved: the {name} loop has beaten again since"
            if not await repo.auto_resolve_id(inc.id, note=note):
                continue
            resolved += 1
            log.info(
                "incident.self_healed",
                incident_id=inc.id,
                action="LOOP_HEARTBEAT_DEAD",
                loop=name,
            )
            audit = getattr(state, "audit_logger", None)
            if audit is not None:
                with contextlib.suppress(Exception):
                    await audit.record(
                        action="INCIDENT_AUTO_RESOLVED",
                        user="system",
                        payload={
                            "incident_id": inc.id,
                            "incident_action": "LOOP_HEARTBEAT_DEAD",
                            "loop": name,
                            "note": note,
                        },
                    )
        except Exception as e:  # noqa: BLE001
            log.warning(
                "incident.self_heal_err",
                incident_id=getattr(inc, "id", None),
                err=str(e),
            )
    return resolved
