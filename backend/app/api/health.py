"""Step 36 — full /api/health + /api/quotas + /api/cache + /api/alerts.

When MarketData / Engine are not yet wired into app.state, the helpers below
fall back to safe defaults so the dashboard can still render.

P.46.A added `/api/health/summary` — single aggregated endpoint that the
new `SystemStatusBadge` polls for one green/amber/red operator indicator.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from fastapi import APIRouter, Request

from app.deps import get_write_queue

# P.90 B8 — version identity. Committed default is "dev"; the PyInstaller
# build stamps app/_version.py from the .iss AppVersion (tra_trading.spec),
# so a packaged binary reports its real release here. The fallback keeps
# the health endpoints alive even if the module goes missing.
try:
    from app._version import APP_VERSION
except Exception:  # pragma: no cover — belt-and-braces
    APP_VERSION = "dev"

# `resource` is POSIX-only — guard the import for Windows.
try:
    import resource  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover — Windows path
    resource = None  # type: ignore[assignment]


router = APIRouter(prefix="/api", tags=["health"])
log = structlog.get_logger("api.health")
_started_at = datetime.now(UTC).replace(tzinfo=None)


def _memory_mb() -> float:
    """Cross-platform best-effort RSS in MB."""
    try:
        if os.name == "posix" and resource is not None:
            return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    except Exception:  # pragma: no cover
        pass
    try:
        import psutil  # type: ignore[import-not-found]
        return psutil.Process().memory_info().rss / (1024 * 1024)
    except Exception:
        return 0.0


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    try:
        write_queue = get_write_queue(request)
        depth = write_queue.depth() if hasattr(write_queue, "depth") else 0
    except Exception:
        depth = 0

    uptime_s = int(
        (
            datetime.now(UTC).replace(tzinfo=None) - _started_at
        ).total_seconds()
    )

    # Engine status (optional — may not be wired yet).
    engine_state: dict[str, Any] = {"running": False, "killed": False, "paused": False}
    try:
        engine = request.app.state.engine
        engine_state = {
            "running": getattr(engine, "running", False),
            "killed": getattr(getattr(engine, "kill", None), "killed", False),
            "paused": getattr(engine, "paused", False),
        }
    except AttributeError:
        pass

    # Provider statuses.
    providers: dict[str, str] = {}
    # P.100 P0.1 — whether the SDK-level HTTP timeouts actually got installed
    # on the broker's own requests.Session. alpaca-py builds that session
    # itself and passes NO timeout, so a hung close/cancel could block
    # forever; we wrap `_session.request` at construction. That wrap reaches
    # into a PRIVATE attribute, so an SDK rename must degrade to today's
    # behaviour rather than break the constructor — which means the only
    # honest way to know it took effect is to READ IT BACK. Surfaced here
    # (`{trading: bool, data: bool}`) so a LIVE operator can verify it
    # against real endpoints; None when the broker exposes no such report
    # (DemoBroker, or an older client).
    broker_session_timeouts: dict[str, bool] | None = None
    # P.103 (O1) — the websocket streams (None off a real broker client).
    broker_streams: dict[str, Any] | None = None
    with contextlib.suppress(Exception):
        _rep = getattr(request.app.state.market_data.alpaca, "stream_report", None)
        if callable(_rep):
            broker_streams = _rep()
    try:
        md = request.app.state.market_data
        _alp_health = await md.alpaca.health()
        providers["alpaca"] = _alp_health.get("status", "UNKNOWN")
        _st = _alp_health.get("session_timeouts")
        if isinstance(_st, dict):
            broker_session_timeouts = _st
        providers["anthropic"] = (await md.anthropic.health()).get("status", "DISABLED") if md.anthropic else "DISABLED"
        providers["finnhub"] = "OK" if md.finnhub and md.finnhub._enabled else "DISABLED"
        providers["flexis"] = "OK" if md.flexis.enabled else "DISABLED"
    except AttributeError:
        providers = {"alpaca": "UNWIRED"}

    # Regime.
    regime = "UNKNOWN"
    with contextlib.suppress(AttributeError):
        regime = request.app.state.regime_history.current or "UNKNOWN"

    # WS clients.
    ws_clients = 0
    try:
        bc = request.app.state.broadcaster
        ws_clients = sum(len(s) for s in getattr(bc, "_subs", {}).values())
    except AttributeError:
        pass

    # P.44 — in DEMO mode, surface which price feed is live so the UI
    # can tell the operator honestly: "live" (real yfinance prices),
    # "replay" (parquet cache), or "simulated" (synthetic fallback).
    demo_data_source: str | None = None
    demo_data_provider: str | None = None
    most_recent_bar_age_s: int | None = None
    try:
        broker = request.app.state.alpaca
        demo_data_source = getattr(broker, "data_source", None)
        # P.49 — which real-bar source family is live: "alpaca"
        # (real-time IEX), "yfinance" (~15min delayed), or "synthetic".
        demo_data_provider = getattr(broker, "data_provider", None)
        # P.46.A.7 — age of most recent real bar so the UI can show
        # "data: LIVE (2 min old)" vs "data: DEGRADED (retrying)".
        last_real = getattr(broker, "_last_real_bar_ts", None)
        if isinstance(last_real, datetime):
            ts = last_real if last_real.tzinfo else last_real.replace(tzinfo=UTC)
            most_recent_bar_age_s = int(
                (datetime.now(UTC) - ts).total_seconds()
            )
    except AttributeError:
        pass

    return {
        "status": "OK",
        "uptime_seconds": uptime_s,
        "engine": engine_state,
        "regime": regime,
        "ws_clients": ws_clients,
        "providers": providers,
        "broker_session_timeouts": broker_session_timeouts,
        "broker_streams": broker_streams,
        "db": {"write_queue_depth": depth},
        "memory_mb": round(_memory_mb(), 1),
        # P.91 — the EFFECTIVE trading venue ("paper" | "live" | None) and
        # which credential slot powers it ("user" | "builtin" | None). The
        # old `alpaca_paper` field echoed the CONFIG flag (never the
        # keychain-resolved value) and the flag itself is retired.
        "venue": getattr(request.app.state, "trading_venue", None),
        "credential_origin": getattr(request.app.state, "credential_origin", None),
        "demo_data_source": demo_data_source,
        "demo_data_provider": demo_data_provider,
        "most_recent_bar_age_s": most_recent_bar_age_s,
        "version": "0.1.0",
        # P.90 B8 — the release identity ("p48.2" in a packaged build,
        # "dev" in a source checkout). Distinct from the legacy static
        # "version" field above, which predates version stamping.
        "app_version": APP_VERSION,
    }


@router.get("/quotas")
async def quotas(request: Request) -> dict[str, str]:
    """Provider quota counters — actual / cap per minute.

    Returns "X/cap" strings so the frontend can color-code on threshold.
    """
    out: dict[str, str] = {
        "finnhub": "0/12",
        "yfinance": "0/100",
        "flexis": "0/50",
        "anthropic": "0/—",
    }
    try:
        md = request.app.state.market_data
        if getattr(md, "finnhub", None):
            window = getattr(md.finnhub, "_call_window", [])
            out["finnhub"] = f"{len(window)}/{md.finnhub._calls_per_minute}"
    except AttributeError:
        pass
    return out


@router.get("/cache")
async def cache(request: Request) -> dict[str, Any]:
    """Cache stats — daily-bar cache + quote cache."""
    out = {"active": 0, "expired": 0, "hit_pct": 0.0}
    try:
        md = request.app.state.market_data
        out["active"] = (1 if md._daily_cache and not md._daily_cache.expired(3600) else 0) + len(md._quote_cache)
    except AttributeError:
        pass
    return out


@router.get("/alerts")
async def alerts(request: Request) -> list[dict[str, Any]]:
    """P.90 B9 — the AlertSink's bounded recent history (newest first).
    Was a hardcoded [] for 40+ phases while the sink collected alerts
    nobody could read."""
    try:
        sink = request.app.state.alert_sink
        return [
            {
                "kind": a.kind,
                "severity": a.severity,
                "title": a.title,
                "body": a.body,
                "fields": a.fields,
                "ts": a.ts.isoformat(),
            }
            for a in reversed(getattr(sink, "recent", []) or [])
        ]
    except AttributeError:
        return []


@router.get("/health/tasks")
async def health_tasks(request: Request) -> dict[str, Any]:
    """P.28.A6 — periodic-task heartbeat status.

    Every lifespan periodic loop bumps a heartbeat at the end of each
    cycle. Returns one entry per task with `last_heartbeat_ts` and
    a computed `alive` boolean. Operator dashboard surfaces dead loops
    so silent task failures become visible.
    """
    try:
        repo = request.app.state.heartbeat_repo
    except AttributeError:
        return {"status": "unwired", "tasks": []}
    rows = await repo.list_all()
    return {
        "status": "ok",
        "tasks": [
            {
                "name": r.name,
                "last_heartbeat_ts": r.last_heartbeat_iso,
                "expected_interval_s": r.expected_interval_s,
                "alive": r.alive,
                # P.83 — a ticks-but-fails loop surfaces its failure here.
                "last_error": r.last_error,
                "last_error_at": r.last_error_at,
                # P.101 review 19 — False: a row left from a loop THIS
                # process does not run (not a dead loop); None: unknown.
                "spawned": r.spawned,
                # P.101 review 19 — a real-money safety loop.
                "safety": r.safety,
                # P.101 review 20 — started this session less than one
                # tolerance ago and not beaten yet: starting, not dead (the
                # watchdog's own spawn grace).
                "in_grace": r.in_grace,
            }
            for r in rows
        ],
    }


# P.46.A — audit-action patterns that count as errors / warnings for the
# `/api/health/summary` rollup. Matched as suffix (endswith) or prefix.
_ERROR_SUFFIXES = ("_FAILED", "_ERR", "_ERROR")
_ERROR_PREFIXES = (
    "KILL_SWITCH_",
    "DAILY_LOSS_KILL_",
    "BREAKER_KILL_",
    "RECONCILER_DRIFT_",
)
_WARNING_PREFIXES = (
    "BASELINE_BOOK_PAUSED",
    "BASELINE_RESTART_ORPHANED",
    "DEMO_KILL_FLAG_CLEARED_ON_BOOT",
    "DAILY_LOSS_KILL_FLAG_SKIPPED_DEMO",
    # P.99 — another process appended to the audit file; the logger re-linked
    # the chain. Worth seeing, not an incident.
    "AUDIT_CHAIN_FOREIGN_WRITE_DETECTED",
    # P.99 INC-4 — Windows ended the session (orderly shutdown / restart /
    # update restart) while the app ran. Operator decision: a warning, not
    # a red badge or an incident. Power loss and crashes stay CRITICAL.
    "PROCESS_RESTART_AFTER_OS_SESSION_END",
    # P.101 review 9 — the reconciler cannot read its saved liquidation
    # ids. Bookkeeping is degraded; nothing on the order path is held, so
    # it is a warning, not a red badge.
    "RECONCILER_LIQ_IDS_UNREADABLE",
    # P.101 review 12 — a saved sleeve lock or reallocator cut that is not
    # a usable number was replaced by a hold at 0 on a relaunch/mode switch.
    "SLEEVE_LOCK_UNUSABLE_ON_REWIRE",
    "SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE",
)


def _classify_audit_action(action: str) -> str:
    """Return 'error' / 'warning' / 'info' for an audit action string."""
    if not action:
        return "info"
    upper = action.upper()
    if any(upper.endswith(s) for s in _ERROR_SUFFIXES):
        return "error"
    if any(upper.startswith(p) for p in _ERROR_PREFIXES):
        return "error"
    if any(upper.startswith(p) for p in _WARNING_PREFIXES):
        return "warning"
    return "info"


# P.90 B2 — audit actions that mean money-path damage or a tripped safety
# control. ONE of these in the past hour turns the badge red: until B9's
# alert fan-out, the red badge is the operator's only push-adjacent signal.
# DEMO-bypass variants (…_SKIPPED_DEMO) deliberately do NOT match.
_CRITICAL_EXACT = frozenset({
    "TRADE_CLOSE_FAILED",           # P.89 — a close the broker refused
    "RECONCILED_ORPHAN_READOPTED",  # P.89 — live position behind a CLOSED row
    # P.107 — a broker key swap stranded open positions on the PREVIOUS
    # account. They were not closed, carry no price and no P&L, and this
    # install can no longer manage them.
    "RECONCILED_ORPHANED_ACCOUNT_CHANGED",
    "DAILY_LOSS_KILL_FLAG_WRITTEN",  # real-money multi-day lockout written
    "RECONCILER_DEGRADED",          # P.90 B9 — fills not syncing (~5 min)
    # P.91 — real-account safety events (all LIVE-only emitters):
    "LIVE_ACCOUNT_BLOCKED",         # broker says the account may not trade
    "LIVE_BROKER_READ_STALLED",     # live account unreadable >10 min (bot dark)
    # P.103 (M1) — a failed mode switch whose switch back failed too: the
    # engine is torn down and nothing trades until a relaunch.
    "MODE_SWITCH_REVERT_FAILED",
    # P.107 — a SUCCESSFUL switch that left real positions open in the mode
    # it left. Every exit path is mode-scoped, so those rows are no longer
    # managed by this app at all; only the broker-side bracket legs remain
    # and an intraday bracket's legs expire at the close.
    "MODE_SWITCH_ORPHANED_POSITIONS",
    "LIVE_VENUE_MISMATCH",          # LIVE executor not on a live-venue client
    "PAPER_VENUE_MISMATCH",         # PAPER executor on a LIVE-venue client
    "LIVE_PROMOTION_OVERRIDE",      # operator overrode the promotion gate (B4)
    # P.100 review C06 — a strategy armed on a typed override was stood down
    # in the running process when the override lapsed and the gate still
    # refused it. The operator was told the override would expire; they must
    # also be told it did, and what stopped.
    "LIVE_PROMOTION_OVERRIDE_EXPIRED",
    "LIVE_ARMING_RECORD_MISSING",
    # P.92 — a RED wiring gap means a real-money control is not attached to
    # the running engine; that must alert like any other critical event.
    "WIRING_GAP_CRITICAL",
    # P.95 — the loop that trades stopped ticking. Exit management, the
    # max-hold sweep and the EOD flatten all run on that tick, so a stall
    # is not a performance note.
    "STRATEGY_TICK_STALLED",
    "LIVE_COUNTER_LOCK_TIMEOUT",
    # P.101 review 7 — closes are held because the saved close guards
    # cannot be read; nothing exits until they can.
    "CLOSE_GUARDS_UNREADABLE",
    # P.101 review 8 — entries are held for the same reason: a broker order
    # the book cannot see may already be working on a symbol.
    "ENTRY_GUARDS_UNREADABLE",
    # P.95 — the app came back from a crash and, thanks to the ~2h
    # keep-alive relaunch, resumed real-money trading unattended with
    # every gate still satisfied. Nothing said so before this.
    "PROCESS_RESTART_UNEXPECTED",
    # P.95 — backups were failing silently behind a heartbeat that read
    # "alive" regardless. One disk failure loses the DB, every backup and
    # the hash-chained audit trail together.
    "LOCAL_BACKUP_FAILED",
    # P.100 P0.2 — the emergency flatten finished with positions it
    # could NOT confirm closed (a timed-out close is deliberately not
    # retried, and a blown phase budget leaves rows unattempted). The
    # operator must be told the kill is engaged but not proven flat.
    "KILL_SWITCH_INCOMPLETE",
    # P.100 P0.4 — the persisted LIVE daily counters are unreadable,
    # so every LIVE entry is refused until they recover. Intended
    # direction, but a silent permanent halt is its own failure.
    "LIVE_DAILY_COUNTERS_UNAVAILABLE",
    # P.100 B4 — a boot re-armed real-money trading on a persisted
    # typed override while the promotion gate still refuses the
    # strategy. The original override row is long outside the badge
    # window by then; this is the event that says it happened AGAIN.
    "LIVE_PROMOTION_OVERRIDE_REPLAYED",
    # P.100 review C21 — a LIVE order was sent, its answer was lost, and the
    # lookup by client order id could not confirm it. It may be a real open
    # position the book cannot see yet.
    "LIVE_SUBMIT_OUTCOME_UNKNOWN",
    # P.100 review C01 — a close was sent and its answer was lost. It is
    # deliberately not re-sent; the position may or may not still be open.
    "TRADE_CLOSE_OUTCOME_UNKNOWN",
    # P.101 review 19 — a real-money safety loop (the daily-loss breaker,
    # the drawdown throttle, the reconciler, the override expiry or the
    # equity writer) stopped beating. Its control is not being enforced.
    "LOOP_HEARTBEAT_DEAD",
})
_CRITICAL_PREFIXES = (
    "KILL_SWITCH_ENGAGED",   # incl. _API; never matches KILL_SWITCH_CLEARED
    "STRATEGY_EMIT_STORM",   # runaway-emit auto-disable
)


def is_critical_audit_action(action: str) -> bool:
    """P.90 B2 — True when this audit action should force a red badge."""
    if not action:
        return False
    upper = action.upper()
    if upper in _CRITICAL_EXACT:
        return True
    return any(upper.startswith(p) for p in _CRITICAL_PREFIXES)


# P.63.C — a feed is degraded when the broker's own grace-period state machine
# (P.45.A) has dropped to degraded/simulated, OR the last real bar is stale
# beyond ~2 bar intervals (a silently-frozen feed where data_source still
# claims "live"). Shared by the summary handler + the audit-cache loop (which
# emits a DATA_FEED_DEGRADED audit on the rising edge) so they never drift.
FEED_STALE_AGE_S = 600

# P.101 review 20 (CRIT19-2) — the safety-loop verdict is rewritten every 60 s;
# three missed checks and it no longer says anything about the loops.
SAFETY_STATE_MAX_AGE_S = 180


def _today_open_utc(now: datetime) -> datetime | None:
    """P.101 review 19 — today's 9:30 ET open, in UTC (None on a tz
    failure)."""
    try:
        from zoneinfo import ZoneInfo

        et = now.astimezone(ZoneInfo("America/New_York"))
        return et.replace(hour=9, minute=30, second=0, microsecond=0).astimezone(UTC)
    except Exception:  # noqa: BLE001
        return None


def core_feed_state(
    state: Any, now: datetime
) -> tuple[int | None, int, int]:
    """P.101 review 19 — (seconds since the freshest websocket-fed 5-min
    bar ended, how many websocket-fed symbols have none in FEED_STALE_AGE_S,
    how many there are). Only for a real broker client: DEMO's own feed
    state machine covers DEMO. (None, 0, 0) when not applicable. The
    broker-wide last-bar stamp is set by any REST fetch, so on its own it
    read a dead websocket stream as healthy while the small-cap poll ran.
    P.103 (F1) — only bars the stream made in this process count; a symbol it
    has not delivered yet is measured from when this process began waiting
    on it (so a relaunch reads neither a backfilled bar nor an instant
    outage)."""
    try:
        md = getattr(state, "market_data", None)
        broker = getattr(state, "alpaca", None)
        if md is None or broker is None or type(broker).__name__ != "AlpacaClient":
            return (None, 0, 0)
        # P.101 review 20 — the stream's own bars: REST-rescued bars in a
        # core ring do not count.
        ages = md.ws_bar_ages(now, since=_today_open_utc(now), stream_only=True)
        if not ages:
            return (None, 0, 0)
        known = [a for a in ages.values() if a is not None]
        freshest = int(min(known)) if known else None
        stale = sum(1 for a in ages.values() if a is None or a > FEED_STALE_AGE_S)
        return (freshest, stale, len(ages))
    except Exception:  # noqa: BLE001
        return (None, 0, 0)


# P.101 review 20 — a refilled core ring is fetched again once it passes
# FEED_STALE_AGE_S on the 60 s small-cap poll, and a completed-only REST answer
# adds under 5 minutes: a ring the rescue is really carrying is never older.
RESCUE_CARRY_MAX_AGE_S = FEED_STALE_AGE_S + 300


def core_rest_rescue(
    state: Any, now: datetime
) -> tuple[int | None, int | None, str | None]:
    """P.101 review 20 — the REST rescue of the websocket-fed (core)
    symbols whose stream has delivered no bar since the rescue first refilled
    them: (carried, lapsed, poll_error).

    ``carried``: marked symbols whose ring the rescue is actually keeping
    current (a bar that ended within RESCUE_CARRY_MAX_AGE_S) while the poll
    succeeds. ``lapsed``: the other marked symbols — the poll is failing, or
    a marked ring is no longer being refilled (a marker is cleared only by a
    stream bar, so it outlives a dead poll and the night). ``poll_error``:
    the small-cap poll's last error. (None, None, None) off a real broker
    client (as for core_feed_state). Never raises."""
    try:
        md = getattr(state, "market_data", None)
        broker = getattr(state, "alpaca", None)
        if md is None or broker is None or type(broker).__name__ != "AlpacaClient":
            return (None, None, None)
        marked = list(md.ws_rescued_symbols())
        err = getattr(md, "last_poll_error", None) or None
        if not marked:
            return (0, 0, err)
        ages = md.ws_bar_ages(now, since=_today_open_utc(now))
        carried = 0
        # P.103 (feed#1) — the rescue runs only in market hours: outside
        # them nothing is being carried (round 20 counted every marked
        # symbol carried from midnight to the open).
        _in_rth = True
        with contextlib.suppress(Exception):
            from app.modules.market_data.alpaca_client import AlpacaClient

            _in_rth = bool(AlpacaClient._in_rth(now))
        if not err and _in_rth:
            carried = sum(
                1
                for s in marked
                if ages.get(s) is not None and ages[s] <= RESCUE_CARRY_MAX_AGE_S
            )
        return (carried, len(marked) - carried, err)
    except Exception:  # noqa: BLE001
        return (None, None, None)


def core_stream_silent(state: Any, now: datetime) -> bool:
    """P.101 review 20 — in market hours, past the open's first
    FEED_STALE_AGE_S: no websocket-fed (core) symbol has a bar FROM THE
    STREAM that ended in the last FEED_STALE_AGE_S (or none since the open).
    Bars the REST rescue pushed into the core rings do not count. False off
    a real broker client. Never raises."""
    try:
        _in_rth = True
        try:
            from app.modules.market_data.alpaca_client import AlpacaClient

            _in_rth = AlpacaClient._in_rth(now)
        except Exception:  # noqa: BLE001
            pass
        age, _stale, n = core_feed_state(state, now)
        open_utc = _today_open_utc(now)
        return bool(
            _in_rth
            and n
            and (age is None or age > FEED_STALE_AGE_S)
            and open_utc is not None
            and (now - open_utc).total_seconds() > FEED_STALE_AGE_S
        )
    except Exception:  # noqa: BLE001
        return False


def core_stream_judged(now: datetime) -> bool:
    """P.103 (feed#2) — whether the stream is judged at `now`: in market
    hours, past the open's first FEED_STALE_AGE_S (as core_stream_silent)."""
    try:
        from app.modules.market_data.alpaca_client import AlpacaClient

        if not AlpacaClient._in_rth(now):
            return False
    except Exception:  # noqa: BLE001
        pass
    open_utc = _today_open_utc(now)
    return open_utc is not None and (now - open_utc).total_seconds() > FEED_STALE_AGE_S


def core_stream_stopped_state(state: Any, now: datetime, n: int | None) -> bool | None:
    """P.103 (feed#2) — whether the websocket stream has stopped: None when
    there is no core symbol or the stream is not judged now (outside market
    hours, the open's first minutes), else core_stream_silent. Round 20
    reported False there, and the row that closed a feed incident at the
    close said the stream was not stopped while it still was."""
    if not n or not core_stream_judged(now):
        return None
    return core_stream_silent(state, now)


def feed_audit_payload(
    state: Any, now: datetime, *, bar_age_s: int | None, data_source: str | None
) -> dict[str, Any]:
    """P.101 review 20 — the DATA_FEED_DEGRADED / DATA_FEED_RECOVERED
    payload: the broker stamp's age and source, the websocket-fed symbols'
    own freshness, whether the stream itself has stopped, and how many core
    symbols the REST rescue is carrying. Never raises."""
    core_age: int | None = None
    core_stale: int | None = None
    core_n: int | None = None
    with contextlib.suppress(Exception):
        core_age, core_stale, core_n = core_feed_state(state, now)
    stopped = core_stream_stopped_state(state, now, core_n)
    carried, lapsed, poll_err = core_rest_rescue(state, now)
    payload: dict[str, Any] = {
        "bar_age_s": bar_age_s,
        "data_source": data_source,
        "core_bar_age_s": core_age,
        "core_symbols_stale": core_stale,
        "core_symbols": core_n,
        "core_stream_stopped": stopped,
        "core_symbols_rest_rescued": carried,
        "core_rest_rescue_lapsed": lapsed,
    }
    if stopped:
        parts: list[str] = []
        if carried:
            parts.append(
                f" The REST poll is refilling {carried} of them whenever they "
                "have no bar that ended in the last 10 minutes, so the "
                "strategies are reading REST bars for those symbols (up to "
                "about 15 minutes old) until the stream delivers again."
            )
        if poll_err:
            parts.append(
                f" The REST poll that would refill them is failing ({poll_err})."
            )
        elif lapsed:
            parts.append(
                f" The REST poll has not refilled {lapsed} of them in the last "
                "15 minutes."
            )
        if not parts:
            parts.append(" The REST poll has not refilled them yet.")
        payload["note"] = (
            f"None of the {core_n} core symbols has a 5-minute bar from the "
            "websocket stream that ended in the last 10 minutes of market "
            "hours." + "".join(parts)
        )
    elif stopped is None and core_n:
        # P.103 (feed#2) — say it is not judged, and how old the stream's
        # newest core bar is, so a row written at the close does not read
        # as "the stream is fine".
        _newest = None
        with contextlib.suppress(Exception):
            _newest = state.market_data.newest_stream_bar_end()
        _age = (
            " The newest core bar from the stream ended "
            f"{int((now - _newest).total_seconds())} s ago."
            if _newest is not None
            else " The stream has delivered no core bar since the app started."
        )
        payload["note"] = (
            "The websocket stream is only judged in market hours (from 10 "
            "minutes after the open), so this row does not say whether it "
            "is delivering." + _age
        )
        # P.103 round 23 (surfaces#2) — why it is not judged: a row written
        # in the open's first 10 minutes is in market hours, and a real
        # recovery there must not read as "outside market hours".
        _why = "market_closed"
        with contextlib.suppress(Exception):
            from app.modules.market_data.alpaca_client import AlpacaClient

            if AlpacaClient._in_rth(now):
                _why = "opening_minutes"
        payload["stream_not_judged"] = _why
    return payload


def is_critical_in_context(
    action: str, *, mode: str | None = None, in_rth: bool | None = None
) -> bool:
    """P.95 — some actions are only an emergency in a LIVE session.

    `DATA_FEED_DEGRADED` is deliberately WARN-only globally: paging on a
    feed blip overnight or at the weekend would fill the ledger with
    noise and train the operator to ignore the channel. During a LIVE
    session it means something else entirely — new entries have silently
    stopped while real money is deployed — so it escalates there.

    Context may only ESCALATE. Anything already globally critical stays
    critical in every mode and at every hour.

    P.104 — PAPER escalates too, during RTH. The LIVE-only rule was written
    when PAPER was a rehearsal; in practice it is the book the operator
    actually watches, and gating the page on LIVE is exactly why a dead
    websocket feed ran unnoticed from 2026-09-18 to 2026-09-22: the core
    rings were frozen for two full sessions behind an amber badge that
    never paged anyone. A feed outage in a session is worth a push in any
    mode that trades; DEMO stays quiet because its data is synthetic.
    Off-hours is still silent in every mode — that was always right.
    """
    if is_critical_audit_action(action):
        return True
    if str(action or "").upper() != "DATA_FEED_DEGRADED":
        return False
    return str(mode or "").upper() in {"LIVE", "PAPER"} and bool(in_rth)


def compute_feed_health(
    state: Any, now: datetime
) -> tuple[bool, int | None, str | None, str | None]:
    """Returns (feed_degraded, bar_age_s, data_source, data_provider)."""
    data_source: str | None = None
    data_provider: str | None = None
    bar_age_s: int | None = None
    try:
        broker = state.alpaca
        data_source = getattr(broker, "data_source", None)
        data_provider = getattr(broker, "data_provider", None)
        last_real = getattr(broker, "_last_real_bar_ts", None)
        if isinstance(last_real, datetime):
            if last_real.tzinfo is None:
                last_real = last_real.replace(tzinfo=UTC)
            bar_age_s = int((now - last_real).total_seconds())
    except AttributeError:
        pass
    # P.90 B2 — the bar-age clause is RTH-gated: no bars arrive
    # overnight/weekends, and an 8h age at 6am is normal, not a
    # degraded feed. (AlpacaClient's own data_source property applies
    # the same gate; DemoBroker's grace-period machine handles DEMO.)
    _in_rth = True
    try:
        from app.modules.market_data.alpaca_client import AlpacaClient

        _in_rth = AlpacaClient._in_rth(now)
    except Exception:
        pass
    # P.101 review 19 — the websocket-fed symbols the strategies trade: in
    # RTH, none of them with a bar for FEED_STALE_AGE_S (or none since the
    # open) is a degraded feed, whatever the REST poll keeps stamping.
    # P.101 review 20 — bars the REST rescue pushed do not count.
    _core_dead = core_stream_silent(state, now)
    degraded = bool(
        (data_source in ("degraded", "simulated"))
        or (
            bar_age_s is not None
            and bar_age_s > FEED_STALE_AGE_S
            and _in_rth
        )
        or _core_dead
    )
    return degraded, bar_age_s, data_source, data_provider


# ── P.90 B8 / P.99 — update-available check (best-effort, fail-silent) ───
#
# A newer installer in the folder this build's installer ran from (or, in a
# source checkout, the repo's dist/) means "a fix exists but isn't running".
# Everything here is wrapped so a failure can never break /health/summary.

_INSTALLER_RE = re.compile(
    r"^TraTrading-Setup-(p\d+(?:\.\d+)*)\.exe$", re.IGNORECASE
)
# P.99 — the canonical, version-less installer. Its release comes from the
# file's own version resource (Inno Setup stamps AppVersion as ProductVersion).
_CANONICAL_INSTALLER = "tratrading-setup.exe"
# P.99 — the note the installer leaves beside the installed exe: where it ran
# from (installer/tra_trading.iss CurStepChanged).
INSTALLER_SOURCE_FILE = "installer-source.txt"
# Cache the directory scan on app.state (~10 min) — the badge polls the
# summary every 5s and must not hit the filesystem each time.
_INSTALLER_SCAN_TTL_S = 600.0
# P.99 — the scan runs in a worker thread and the summary waits at most this
# long for it, so a slow folder can never stall the 5 s poll.
_INSTALLER_SCAN_TIMEOUT_S = 2.0
# P.95/P.99 — no developer path is baked in. A source checkout looks in its
# own repo `dist/`; an installed build looks where its installer ran from,
# then beside its own exe.
_DRIVE_FIXED = 3
# Windows file attributes meaning "the bytes aren't on this disk": opening
# such a file makes OneDrive (or another sync client) download it.
_NOT_LOCAL_ATTRIBUTES = 0x1000 | 0x40000 | 0x400000  # OFFLINE | RECALL_ON_OPEN | RECALL_ON_DATA_ACCESS


def _parse_p_version(v: Any) -> tuple[int, ...] | None:
    """Parse a p-version string ("p48.2") into a numeric tuple ((48, 2)).

    Numeric tuples compare correctly where strings don't: p48.10 > p48.9.
    Returns None for anything that isn't a p-version ("dev", garbage, None).
    """
    if not isinstance(v, str):
        return None
    m = re.fullmatch(r"[pP](\d+(?:\.\d+)*)", v.strip())
    if not m:
        return None
    try:
        return tuple(int(part) for part in m.group(1).split("."))
    except ValueError:  # pragma: no cover — regex already guarantees digits
        return None


def _installer_source_dir(exe_dir: str) -> str | None:
    """P.99 — the folder the installer ran from, per the note it left beside
    the installed exe; None when there is no note."""
    try:
        text = Path(exe_dir, INSTALLER_SOURCE_FILE).read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return None
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip().lower() == "source_dir" and value.strip():
            return value.strip()
    return None


def _installer_dirs() -> list[str]:
    """Where to look for newer installers, in order.

    P.99: ``TRA_INSTALLERS_DIR`` (one or more folders, ``os.pathsep``-
    separated) → an installed build: the folder its installer ran from, then
    the exe's own folder → a source checkout: the repo's ``dist/``. Before
    this, an installed build only looked beside its exe, where no installer
    ever is, so the update chip could never light."""
    env = os.environ.get("TRA_INSTALLERS_DIR")
    if env:
        return [d for d in env.split(os.pathsep) if d.strip()]
    if getattr(sys, "frozen", False):
        dirs: list[str] = []
        try:
            exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        except Exception:  # noqa: BLE001 — fail-silent by design
            return dirs
        source = _installer_source_dir(exe_dir)
        if source:
            dirs.append(source)
        dirs.append(exe_dir)
        return dirs
    return [str(Path(__file__).resolve().parents[3] / "dist")]


def _is_fixed_drive(directory: str) -> bool:
    """P.99 — only scan local fixed disks. A network share, removable disk or
    optical drive can take seconds to answer (or wake hardware)."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        root = os.path.splitdrive(os.path.abspath(directory))[0]
        if not root or root.startswith("\\\\"):
            return False
        return ctypes.windll.kernel32.GetDriveTypeW(root + "\\") == _DRIVE_FIXED
    except Exception:  # noqa: BLE001
        return False


def _is_cloud_placeholder(entry: os.DirEntry) -> bool:
    """P.99 — True when a file's bytes live only in the cloud (a OneDrive
    placeholder): reading its version would download it. Uses the attributes
    the directory listing already returned, so the check itself opens
    nothing."""
    try:
        attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    except OSError:
        return True
    return bool(attrs & _NOT_LOCAL_ATTRIBUTES)


def _pe_product_version(path: str) -> str | None:
    """P.99 — the ProductVersion string from a Windows executable's version
    resource (Inno Setup stamps AppVersion there), NULs stripped. None when
    the file has none, or off Windows."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        ver = ctypes.WinDLL("version")
        ver.GetFileVersionInfoSizeW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        ver.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        ver.GetFileVersionInfoW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        ver.GetFileVersionInfoW.restype = wintypes.BOOL
        ver.VerQueryValueW.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.UINT),
        ]
        ver.VerQueryValueW.restype = wintypes.BOOL

        size = ver.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        address = ctypes.addressof(buf)
        if not ver.GetFileVersionInfoW(path, 0, size, address):
            return None

        codes: list[str] = []
        ptr = ctypes.c_void_p()
        length = wintypes.UINT()
        if (
            ver.VerQueryValueW(
                address, "\\VarFileInfo\\Translation", ctypes.byref(ptr), ctypes.byref(length)
            )
            and ptr.value
            and length.value >= 4
        ):
            words = (ctypes.c_uint16 * (length.value // 2)).from_address(ptr.value)
            for i in range(0, len(words) - 1, 2):
                codes.append(f"{words[i]:04x}{words[i + 1]:04x}")
        codes += ["040904b0", "040904e4", "000004b0"]

        for code in codes:
            ptr = ctypes.c_void_p()
            length = wintypes.UINT()
            if (
                ver.VerQueryValueW(
                    address,
                    f"\\StringFileInfo\\{code}\\ProductVersion",
                    ctypes.byref(ptr),
                    ctypes.byref(length),
                )
                and ptr.value
                and length.value
            ):
                text = ctypes.wstring_at(ptr.value, length.value)
                text = text.replace("\x00", "").strip()
                if text:
                    return text
    except Exception:  # noqa: BLE001 — fail-silent by design
        return None
    return None


def _installer_entry_version(entry: os.DirEntry) -> str | None:
    """The p-version one directory entry stands for, or None."""
    m = _INSTALLER_RE.match(entry.name)
    if m:
        return m.group(1)
    if entry.name.lower() != _CANONICAL_INSTALLER:
        return None
    if _is_cloud_placeholder(entry):
        return None
    return _pe_product_version(entry.path)


def _newest_local_installer_version() -> str | None:
    """Newest p-version among local installers, else None.

    P.99 — versioned copies (``TraTrading-Setup-p50.0.exe``) are read from
    their names and the canonical ``TraTrading-Setup.exe`` from its own
    version resource, across every folder `_installer_dirs` names. Folders
    off local fixed disks, and cloud-only files, are skipped."""
    best: tuple[tuple[int, ...], str] | None = None
    try:
        for directory in _installer_dirs():
            try:
                if not _is_fixed_drive(directory) or not os.path.isdir(directory):
                    continue
                with os.scandir(directory) as entries:
                    for entry in entries:
                        version = _installer_entry_version(entry)
                        parsed = _parse_p_version(version)
                        if parsed is None or version is None:
                            continue
                        if best is None or parsed > best[0]:
                            best = (parsed, version.strip())
            except OSError:
                continue
    except Exception:  # noqa: BLE001 — fail-silent by design
        pass
    return best[1] if best else None


async def _cached_installer_scan(state: Any) -> str | None:
    """P.99 — the newest local installer version: rescanned at most every
    ~10 min, in a worker thread, awaited for at most
    `_INSTALLER_SCAN_TIMEOUT_S`. A scan still running when the summary stops
    waiting keeps going and fills the cache when it ends; no second scan
    starts while one is running."""
    cached = getattr(state, "installer_scan_cache", None)
    valid = (
        isinstance(cached, tuple)
        and len(cached) == 2
        and isinstance(cached[0], (int, float))
    )
    previous = cached[1] if valid else None
    if valid and (time.monotonic() - cached[0]) < _INSTALLER_SCAN_TTL_S:
        return previous
    if getattr(state, "installer_scan_inflight", False):
        return previous

    state.installer_scan_inflight = True
    task = asyncio.ensure_future(asyncio.to_thread(_newest_local_installer_version))

    def _finished(fut: asyncio.Future) -> None:
        state.installer_scan_inflight = False
        try:
            state.installer_scan_cache = (time.monotonic(), fut.result())
        except BaseException:  # noqa: BLE001 — incl. cancellation
            state.installer_scan_cache = (time.monotonic(), previous)

    task.add_done_callback(_finished)
    try:
        return await asyncio.wait_for(asyncio.shield(task), _INSTALLER_SCAN_TIMEOUT_S)
    except Exception:  # noqa: BLE001 — timeout or a failed scan
        return previous


@router.get("/health/summary")
async def health_summary(request: Request) -> dict[str, Any]:
    """P.46.A — single aggregated operator health endpoint.

    Surfaces the 10 indicators the new SystemStatusBadge in the header
    needs: engine running, kill switch state, breaker tier, strategies
    armed, audit errors/warnings in the past hour, last trade age,
    data source (live/degraded/simulated), clock skew, internet
    connectivity, and DB size. Returns an aggregated `overall` enum
    (green/amber/red) that drives the badge colour.

    Polled by the frontend on a 5s interval. All sub-state lives in
    `app.state` (refreshed by the lifespan probe loops) so this
    endpoint does NO network I/O per call.
    """
    return await build_health_summary(request.app.state)


async def build_health_summary(state: Any) -> dict[str, Any]:
    """P.101 D4 — the summary computation without a Request, so the session
    brief can read the same health facts the badge shows instead of
    re-deriving (and drifting from) them. The route above is unchanged."""
    now = datetime.now(UTC)

    # Engine + kill switch ------------------------------------------------
    engine_running = False
    paused = False
    killed = False
    kill: Any = None
    try:
        engine = state.engine
        engine_running = bool(getattr(engine, "running", False))
        paused = bool(getattr(engine, "paused", False))
        kill = getattr(engine, "kill", None)
        killed = bool(getattr(kill, "killed", False))
    except AttributeError:
        pass
    # P.103 round 25 (API-5) — the switch outlives the engine: a rebuild
    # that failed (or a KILL landing while one runs) leaves an ENGAGED
    # switch on app.state with no engine, and reading the engine alone
    # answered "not killed" while /api/health/kill-reason said otherwise.
    if not killed:
        _st_kill = getattr(state, "kill_switch", None)
        if _st_kill is not None and bool(getattr(_st_kill, "killed", False)):
            kill = _st_kill
            killed = True

    # P.46.G — kill reason for the badge popover.
    kill_reason: str | None = None
    kill_reason_decoded: str | None = None
    if killed:
        # P.101 review 20 (RK19-5) — the running mode's kill (its stamp or
        # its rider), not the row's top-level reason, which is another mode's
        # when this kill rides on that mode's row. A row holding no kill for
        # this mode (or no row, or an unreadable one): the switch's own
        # in-memory reason, else 'reason unknown'.
        try:
            row = await state.engine_state_repo.get("kill_paused")
        except Exception:
            row = None
        try:
            _own = _kill_for_mode(row, _running_kill_mode(kill, state))
        except Exception:
            _own = None
        _mem = getattr(kill, "_kill_reason", None)
        kill_reason = (
            _own.get("reason") if _own is not None
            else (_mem if isinstance(_mem, str) and _mem else None)
        )
        kill_reason_decoded = _decode_kill_reason(kill_reason)

    # Breaker tier --------------------------------------------------------
    breaker_tier = "OK"
    breaker_loss_pct: float | None = None
    try:
        row = await state.engine_state_repo.get("breaker_tier")
        if isinstance(row, dict):
            breaker_tier = str(row.get("tier", "OK"))
            v = row.get("loss_pct")
            breaker_loss_pct = float(v) if v is not None else None
    except Exception:
        # P.68.C4 — don't silently swallow (P.46.B.2 policy). A failed read
        # leaves breaker_tier="OK" (the safe default for the common no-row
        # case), but the failure must be visible in the log rather than
        # masking a possibly non-OK state with no trace.
        log.warning("health.breaker_tier_read_failed", exc_info=True)

    # Strategies armed ----------------------------------------------------
    # P.78.A4 — ONE definition of "armed", shared with every UI surface:
    # armed = ENABLED and SCORED. `len(slots)` counted disabled slots (a
    # disabled strategy stays in slots) AND the non-scored stubs
    # (HELLO_WORLD smoke test, MOMENTUM_DEMO visual heartbeat), so the hero
    # said "11 strategies are watching" while DemoLiveStatus said 10.
    strategies_armed = 0
    try:
        from app.modules.strategies.base import is_scored_strategy

        orchestrator = state.orchestrator
        strategies_armed = sum(
            1
            for sid, slot in getattr(orchestrator, "slots", {}).items()
            if getattr(slot, "enabled", False) and is_scored_strategy(sid)
        )
    except AttributeError:
        pass

    # Audit error/warning counters (past hour) ----------------------------
    # P.50.B2 — the badge polls this endpoint every 5s; scanning 500
    # audit rows + a unified-trades query per poll was ~144k row-scans
    # per day. Lifespan's `_audit_cache_loop` now pre-computes these
    # every 60s into app.state; the inline scan below survives only as
    # the fallback for the first ≤60s after boot (cache not ready).
    errors_1h = 0
    warnings_1h = 0
    critical_1h = 0
    last_trade_ago_s: int | None = None
    # P.107 — rows still OPEN under a mode this app is NOT running.
    cross_mode_orphans: list[dict[str, str]] = []
    if getattr(state, "audit_cache_ready", False):
        errors_1h = int(getattr(state, "audit_errors_1h_cached", 0) or 0)
        warnings_1h = int(getattr(state, "audit_warnings_1h_cached", 0) or 0)
        critical_1h = int(getattr(state, "audit_critical_1h_cached", 0) or 0)
        cached_ts = getattr(state, "last_trade_entry_ts_cached", None)
        if isinstance(cached_ts, datetime):
            ts = cached_ts if cached_ts.tzinfo else cached_ts.replace(tzinfo=UTC)
            # Age is computed at request time so it still ticks between
            # cache refreshes.
            last_trade_ago_s = int((now - ts).total_seconds())
    else:
        try:
            audit_repo = state.audit_repo
            cutoff = now - timedelta(hours=1)
            rows = await audit_repo.recent(limit=500)
            for r in rows:
                ts = getattr(r, "ts", None)
                if ts is None:
                    continue
                # Repo stores naive datetimes (SQLite). Treat as UTC.
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
                if ts < cutoff:
                    continue
                action = getattr(r, "action", "")
                cls = _classify_audit_action(action)
                if cls == "error":
                    errors_1h += 1
                elif cls == "warning":
                    warnings_1h += 1
                if is_critical_audit_action(action):
                    critical_1h += 1
        except Exception:
            pass

        # Last trade age (inline fallback) ---------------------------------
        try:
            trades_repo = state.trades_repo
            rows = await trades_repo.list_recent_unified(
                include_baseline=True, limit=1
            )
            if rows:
                t = rows[0]
                ts = (
                    t.get("entry_time") if isinstance(t, dict)
                    else getattr(t, "entry_time", None)
                )
                if isinstance(ts, str):
                    try:
                        ts = datetime.fromisoformat(ts)
                    except Exception:
                        ts = None
                if isinstance(ts, datetime):
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=UTC)
                    last_trade_ago_s = int((now - ts).total_seconds())
        except Exception:
            pass

    # P.107 — a row left OPEN under a mode this app is NOT running is
    # managed by NOTHING here: the max-hold sweep, the 15:55 flatten, KILL
    # and the reconciler are all mode-scoped. Only the broker-side bracket
    # legs remain, and an intraday bracket's legs are day orders that
    # expire at the close. Until now nothing in the app reported this, so a
    # mode switch could abandon a real position silently and permanently.
    # DEMO rows are excluded: they are virtual, with no broker order.
    try:
        _mode_now = str(getattr(state.settings, "mode", "") or "").upper()
        for _r in (await state.trades_repo.list_open()) or []:
            _src = str(getattr(_r, "source", "") or "").upper()
            if _src and _src != _mode_now and _src != "DEMO":
                cross_mode_orphans.append(
                    {"symbol": str(getattr(_r, "symbol", "") or ""), "source": _src}
                )
    except Exception:
        pass

    # Demo data source + most-recent bar age + P.63.C degraded signal.
    feed_degraded, most_recent_bar_age_s, data_source, data_provider = (
        compute_feed_health(state, now)
    )
    # P.101 review 19 — the websocket-fed symbols' own freshness.
    core_bar_age_s, core_symbols_stale, core_symbols = core_feed_state(state, now)
    # P.101 review 20 — has the stream itself stopped (None off a real
    # broker), and how many core symbols the REST rescue is carrying.
    # P.103 (feed#2) — None when not judged (outside market hours).
    core_stream_stopped: bool | None = core_stream_stopped_state(
        state, now, core_symbols
    )
    (
        core_symbols_rest_rescued,
        _rescue_lapsed,
        _rescue_poll_err,
    ) = core_rest_rescue(state, now)
    # P.101 review 20 — the rescue is failing while the stream is stopped:
    # the poll errors, or a marked core ring is no longer refilled.
    core_rest_rescue_failing: bool | None = (
        bool(core_stream_stopped and (_rescue_lapsed or _rescue_poll_err))
        if core_symbols
        else None
    )

    # Health probes (clock + internet + DB) -------------------------------
    clock_skew_s = getattr(state, "clock_skew_s", None)
    internet_ok = getattr(state, "internet_ok", None)
    internet_last_check = getattr(state, "internet_last_check", None)
    db_size_mb = getattr(state, "db_size_mb", None)
    # P.101 review 19 — how old the clock-skew measurement is (None = never
    # measured this session). A skew that was never measured used to read
    # the same as "no skew".
    clock_skew_age_s: int | None = None
    try:
        _cs = getattr(state, "clock_skew_last_check", None)
        if _cs:
            _cs_dt = datetime.fromisoformat(str(_cs))
            if _cs_dt.tzinfo is None:
                _cs_dt = _cs_dt.replace(tzinfo=UTC)
            clock_skew_age_s = int((now - _cs_dt).total_seconds())
    except Exception:  # noqa: BLE001
        clock_skew_age_s = None
    # P.101 review 19 — the real-money safety loops (breaker, drawdown
    # throttle, reconciler, override expiry, equity writer), as the audit
    # cache loop last saw them. A dead heartbeat reached nothing before.
    _safety = getattr(state, "safety_loops_state", None)
    if not isinstance(_safety, dict):
        _safety = {"dead": [], "erroring": [], "ts": None}
    _dead_safety = [str(x) for x in (_safety.get("dead") or [])]
    _err_safety = [
        e for e in (_safety.get("erroring") or []) if isinstance(e, dict)
    ]
    _mode_now = str(
        getattr(getattr(state, "settings", None), "mode", "") or ""
    ).upper()
    _RED_WHEN_ERRORING_LIVE = {
        "breaker_loop", "drawdown_throttle_loop", "reconciler",
        "override_expiry_loop",
    }
    # P.101 review 20 (CRIT19-2) — how old that verdict is. The audit-cache
    # loop rewrites it every minute; if that loop died, or its check raised
    # every cycle, the last verdict ("nothing dead") stayed on the badge for
    # good and a safety loop that died afterwards reached nothing. `armed_at`
    # (set when the loops are registered) covers a check that never ran.
    # An unparseable stamp is unknown, never stale or fresh.
    _safety_age_s: int | None = None
    _safety_unverified = False
    try:
        _st_ref = _safety.get("ts") or _safety.get("armed_at")
        if _st_ref:
            _st_dt = datetime.fromisoformat(str(_st_ref))
            if _st_dt.tzinfo is None:
                _st_dt = _st_dt.replace(tzinfo=UTC)
            _st_age = int((now - _st_dt).total_seconds())
            if _safety.get("ts"):
                _safety_age_s = _st_age
            _safety_unverified = _st_age > SAFETY_STATE_MAX_AGE_S
    except Exception:  # noqa: BLE001
        _safety_age_s = None
        _safety_unverified = False
    # P.92 — cached results of the last wiring self-check + the incident
    # ledger's open count (both refreshed by the ops loop, never per poll).
    wiring = getattr(state, "wiring_report", None)
    if not isinstance(wiring, dict):
        # Never fabricate "ok": before the first check runs (or if the
        # checker itself failed to cache) the status is unknown.
        wiring = {"status": "unknown", "gaps": [], "acknowledged": []}
    _wiring_gaps = [g for g in (wiring.get("gaps") or []) if isinstance(g, dict)]
    _wiring_red = [g for g in _wiring_gaps if g.get("severity") == "red"]
    open_incidents = getattr(state, "open_incidents", None)

    # Overall rollup ------------------------------------------------------
    overall = "green"
    reasons: list[str] = []
    # RED triggers (hard problems)
    if killed:
        overall = "red"
        reasons.append("kill_switch_engaged")
    if internet_ok is False:
        overall = "red"
        reasons.append("internet_offline")
    if isinstance(clock_skew_s, int) and abs(clock_skew_s) > 1800:
        overall = "red"
        reasons.append(f"clock_skew_{clock_skew_s}s")
    if breaker_tier in ("FLATTEN", "KILL_24H", "KILL_7D"):
        overall = "red"
        reasons.append(f"breaker_{breaker_tier}")
    # P.90 B2 — a dead engine is a hard problem, not a quiet one: the
    # keep-alive relaunch + builtin-key boot mean production always has an
    # engine, so engine_running=False here is a genuine failure.
    if not engine_running:
        overall = "red"
        reasons.append("engine_not_running")
    # P.90 B2 — any critical audit action in the past hour (failed close,
    # re-adopted orphan, kill engaged, real-money lockout, emit storm).
    if critical_1h > 0:
        overall = "red"
        reasons.append(f"critical_events_1h_{critical_1h}")
    # P.92 — a RED wiring gap = a real-money control is not attached to the
    # running engine (only emitted with red severity while mode is LIVE).
    if _wiring_red:
        overall = "red"
        reasons.append(f"wiring_gaps_red_{len(_wiring_red)}")
    # P.101 review 19 — a dead real-money safety loop: its control is not
    # being enforced. Red wherever real or paper money is traded.
    if _dead_safety and _mode_now in ("PAPER", "LIVE"):
        overall = "red"
        reasons.append(f"safety_loops_dead_{len(_dead_safety)}")
    if _mode_now == "LIVE" and any(
        e.get("name") in _RED_WHEN_ERRORING_LIVE for e in _err_safety
    ):
        overall = "red"
        reasons.append(f"safety_loops_erroring_{len(_err_safety)}")
    # P.101 review 20 (CRIT19-2) — nobody has checked the safety loops for
    # minutes: in LIVE a dead breaker would go unnoticed.
    if _safety_unverified and _mode_now == "LIVE":
        overall = "red"
        reasons.append("safety_loops_unverified")
    # AMBER triggers (degraded but trading)
    if overall == "green":
        if _dead_safety:
            overall = "amber"
            reasons.append(f"safety_loops_dead_{len(_dead_safety)}")
        if _err_safety:
            overall = "amber"
            reasons.append(f"safety_loops_erroring_{len(_err_safety)}")
        if _safety_unverified:
            overall = "amber"
            reasons.append("safety_loops_unverified")
        if breaker_tier in ("WARN", "PAUSE"):
            overall = "amber"
            reasons.append(f"breaker_{breaker_tier}")
        if errors_1h > 5:
            overall = "amber"
            reasons.append(f"errors_1h_{errors_1h}")
        if data_source == "simulated":
            overall = "amber"
            reasons.append("data_source_simulated")
        # P.90 B2 — stale/degraded feed (RTH-gated in compute_feed_health).
        if feed_degraded:
            overall = "amber"
            reasons.append("feed_degraded")
            # P.101 review 20 — name the websocket stream when it is the
            # cause, and the REST rescue while it carries core symbols.
            if core_stream_stopped:
                reasons.append("websocket_bars_stopped")
            if core_symbols_rest_rescued:
                reasons.append(
                    f"rest_rescue_core_symbols_{core_symbols_rest_rescued}"
                )
            if core_rest_rescue_failing:
                reasons.append("rest_rescue_failing")
        if isinstance(clock_skew_s, int) and abs(clock_skew_s) > 300:
            overall = "amber"
            reasons.append(f"clock_skew_{clock_skew_s}s")
        if isinstance(db_size_mb, (int, float)) and db_size_mb > 1000:
            overall = "amber"
            reasons.append(f"db_size_mb_{db_size_mb}")
        if paused:
            overall = "amber"
            reasons.append("engine_paused")
        # P.92 — any unacknowledged wiring gap degrades to amber (the two
        # ACKNOWLEDGED gaps are listed but never colour the badge).
        if _wiring_gaps:
            overall = "amber"
            reasons.append(f"wiring_gaps_{len(_wiring_gaps)}")
        # P.105 C — the settings this build is reading are not the ones the
        # operator saved. Everything else on the badge is being answered
        # from a different machine's state, so the badge has to say so.
        if getattr(state, "state_redirect_note", None):
            overall = "amber"
            reasons.append("state_redirected")
        # P.105 D — the persisted LIVE toggle could not be read, so gate 1
        # is failing closed. Cleared the moment a read succeeds, so while
        # this is set it is a CURRENT refusal, not a historical one.
        if getattr(state, "live_toggle_unreadable", None):
            overall = "amber"
            reasons.append("live_toggle_unreadable")
        # P.107 — the dead-man's switch is CONFIGURED but its ping is
        # failing. That is worse than not having one: the operator believes
        # something off this machine is watching, and it is not (or it is
        # about to page them for a network fault rather than a dead app).
        # `None` means no URL is set, which is the default and not a fault.
        if getattr(state, "external_heartbeat_ok", None) is False:
            overall = "amber"
            reasons.append("external_heartbeat_failing")
        # P.107 — see the probe above. Amber, not red: the position still
        # has whatever broker-side protection it was given, and the app is
        # otherwise healthy. But it must never be silent again.
        if cross_mode_orphans:
            overall = "amber"
            reasons.append(f"cross_mode_open_positions_{len(cross_mode_orphans)}")

    # P.63.B — single derived "why isn't the bot trading right now?" reason for
    # the dashboard. Priority: killed > paused > breaker > engine-down >
    # market-closed > all-observing > null (actively trading).
    idle_reason: str | None = None
    idle_detail: str | None = None
    if killed:
        idle_reason = "kill_switch"
        idle_detail = kill_reason_decoded or "Kill switch engaged."
    elif paused:
        idle_reason = "paused"
        idle_detail = "Paused by operator — press Resume to continue."
    elif breaker_tier not in ("OK", "", "WARN"):
        # P.64 fix — only the tiers that actually BLOCK entries count as idle.
        # WARN (-2%) is notify-only (it never calls pause()), so flagging it as
        # "not trading right now" was a false alarm; the overall rollup already
        # treats WARN as amber/"degraded but trading". PAUSE/FLATTEN/KILL are
        # caught by the earlier paused/killed branches.
        idle_reason = "breaker"
        loss = (
            f" ({breaker_loss_pct:+.2f}% today)"
            if breaker_loss_pct is not None
            else ""
        )
        idle_detail = f"Daily-loss breaker active: {breaker_tier}{loss}."
    elif not engine_running:
        idle_reason = "engine_down"
        idle_detail = "Engine not running — no broker/credentials, or a boot error."
    else:
        orch = getattr(state, "orchestrator", None)
        # Market-hours gate (PAPER/LIVE; DEMO runs with rth_only=False).
        try:
            if (
                orch is not None
                and getattr(orch, "rth_only", False)
                and not orch._is_rth()
            ):
                idle_reason = "market_closed"
                idle_detail = "Market closed — regular hours are 9:30–16:00 ET."
        except Exception:
            pass
        if idle_reason is None:
            # P.76 — every scored strategy LOCKED ($0)? None is placing paper
            # capital. With start-unlocked this only happens once they've all
            # been locked out for poor records (not at boot).
            try:
                gate = getattr(state, "conviction_gate", None)
                if gate is not None and orch is not None:
                    from app.modules.strategies.base import is_scored_strategy

                    scored = [
                        s for s in getattr(orch, "slots", {})
                        if is_scored_strategy(s)
                    ]
                    if scored and not any(gate.is_proven(s) for s in scored):
                        idle_reason = "all_locked"
                        idle_detail = (
                            "Every strategy is LOCKED ($0) — none is placing "
                            "paper capital right now (each was locked out after "
                            "a poor record; they re-unlock by re-proving an edge)."
                        )
            except Exception:
                pass

    # P.63.C — conviction-eval cadence: detect a stale/silent evaluator.
    conviction_last_eval_ago_s: int | None = None
    try:
        _cts = getattr(state, "last_conviction_eval_ts", None)
        if _cts is not None:
            conviction_last_eval_ago_s = int(
                (now.replace(tzinfo=None) - _cts).total_seconds()
            )
    except Exception:
        pass

    # P.90 B2 — amber signals derived from values computed after the main
    # rollup (idle_reason + conviction cadence). Same downgrade-only rule.
    if overall == "green":
        if idle_reason == "all_locked":
            overall = "amber"
            reasons.append("all_strategies_locked")
        # The conviction loop runs ~every 6h; > 2 missed cycles (plus the
        # ~10-min boot delay) means the evaluator has gone silent. None at
        # boot (no eval yet) deliberately does not trip this.
        if (
            conviction_last_eval_ago_s is not None
            and conviction_last_eval_ago_s > 13 * 3600
        ):
            overall = "amber"
            reasons.append(
                f"conviction_eval_stale_{conviction_last_eval_ago_s}s"
            )

    # P.90 B8 — version identity + update-available (best-effort). The
    # installer-dir scan result is cached on app.state for ~10 min so the
    # 5s badge poll doesn't hit the filesystem every time; P.99 runs it in a
    # worker thread with a bounded wait. Any failure falls through to
    # (None, False) — never breaks the endpoint.
    newest_installer_version: str | None = None
    update_available = False
    try:
        newest_installer_version = await _cached_installer_scan(state)
        running_t = _parse_p_version(APP_VERSION)
        newest_t = _parse_p_version(newest_installer_version)
        # True only when BOTH parse as p-versions and newest is strictly
        # newer — a "dev" run never claims an update is available.
        update_available = (
            running_t is not None
            and newest_t is not None
            and newest_t > running_t
        )
    except Exception:
        pass

    # P.98 A4 — why proposals did NOT become orders, since boot. The
    # `executor_returned_none` bucket was the largest every window and said
    # nothing; the executor now records a reason and the orchestrator counts
    # them by prefix (`executor_blocked:paper_ceiling`, `wide_spread`, …).
    proposal_skips_since_boot: dict[str, int] = {}
    try:
        _sc = getattr(state.orchestrator, "skip_counts", None)
        if _sc:
            proposal_skips_since_boot = {
                str(k): int(v) for k, v in sorted(_sc.items())
            }
    except AttributeError:
        pass

    # P.98 C — the multi-day hold ceiling in force (operator toggle). Surfaced
    # so "hold: 12d 3h left of 30d" in the UI has a stated platform maximum.
    hold_cap_multi_day_days: int | None = None
    honor_registered_holds_multi_day = False
    try:
        from app.modules.risk.config import (
            MAX_HOLD_CAP_MULTI_DAY_SECONDS,
            MAX_HOLD_CAP_SECONDS,
        )

        # The ORCHESTRATOR's own flag is what the sizer actually applies;
        # settings is the fallback before it is built. Reading settings
        # alone would report the shipped default as if it were in force
        # after an operator toggle.
        _orch = getattr(state, "orchestrator", None)
        _flags = getattr(_orch, "sizing_flags", None)
        if isinstance(_flags, dict) and "honor_registered_holds_multi_day" in _flags:
            honor_registered_holds_multi_day = bool(
                _flags["honor_registered_holds_multi_day"]
            )
        else:
            honor_registered_holds_multi_day = bool(
                getattr(state.settings, "honor_registered_holds_multi_day", True)
            )
        hold_cap_multi_day_days = int(
            (
                MAX_HOLD_CAP_MULTI_DAY_SECONDS
                if honor_registered_holds_multi_day
                else MAX_HOLD_CAP_SECONDS
            )
            // 86_400
        )
    except Exception:  # noqa: BLE001
        pass

    # P.98 B3 — the drawdown throttle's last-evaluation stamp. Written on
    # EVERY run_once (unlike `drawdown_throttle_state`, which only moves on
    # tier transitions), so the operator can see the throttle is alive.
    # Best-effort: None on any failure / before the first evaluation.
    drawdown_throttle_last_eval: dict[str, Any] | None = None
    try:
        _last_eval = await state.engine_state_repo.get(
            "drawdown_throttle_last_eval"
        )
        if isinstance(_last_eval, dict):
            drawdown_throttle_last_eval = _last_eval
    except Exception:
        drawdown_throttle_last_eval = None

    return {
        "status": "ok",
        "ts": now.isoformat(),
        "app_version": APP_VERSION,
        "newest_installer_version": newest_installer_version,
        "update_available": update_available,
        "idle_reason": idle_reason,
        "idle_detail": idle_detail,
        "conviction_last_eval_ago_s": conviction_last_eval_ago_s,
        "feed_degraded": feed_degraded,
        # P.101 review 19 — the websocket-fed (core) symbols: seconds since
        # the freshest one's last 5-min bar ended, how many have none in 10
        # minutes, and how many there are (None/0 off a real broker).
        "core_bar_age_s": core_bar_age_s,
        "core_symbols_stale": core_symbols_stale,
        "core_symbols": core_symbols,
        "core_stream_stopped": core_stream_stopped,
        "core_symbols_rest_rescued": core_symbols_rest_rescued,
        "core_rest_rescue_failing": core_rest_rescue_failing,
        "overall": overall,
        "reasons": reasons,
        "engine_running": engine_running,
        "paused": paused,
        "kill_switch_engaged": killed,
        "kill_reason": kill_reason,
        "kill_reason_decoded": kill_reason_decoded,
        "breaker_tier": breaker_tier,
        "breaker_loss_pct": breaker_loss_pct,
        "strategies_armed": strategies_armed,
        "errors_1h": errors_1h,
        "warnings_1h": warnings_1h,
        "critical_1h": critical_1h,
        "last_trade_ago_s": last_trade_ago_s,
        "data_source": data_source,
        "data_provider": data_provider,
        "most_recent_bar_age_s": most_recent_bar_age_s,
        "clock_skew_s": clock_skew_s,
        # P.101 review 19 — None: the skew has not been measured this session.
        "clock_skew_age_s": clock_skew_age_s,
        # P.101 review 19 — the real-money safety loops: which are dead,
        # which are running but failing (with the error).
        "safety_loops": {
            "dead": _dead_safety,
            "erroring": _err_safety[:6],
            "ts": _safety.get("ts"),
            # P.101 review 20 (CRIT19-2) — seconds since the last check (None:
            # not checked yet, or an unreadable stamp) and whether it is too
            # old to trust.
            "age_s": _safety_age_s,
            "unverified": _safety_unverified,
        },
        # P.104 — is the host being held awake right now? `wanted` is the
        # policy (live engine + RTH); `held` is whether the OS actually
        # granted it. The two differing is the signal that matters: a
        # wanted-but-not-held lock means the machine can still sleep
        # mid-session, which is what cost 185.9 h of frozen process in 32
        # days. None on platforms with no such concept.
        "keep_awake": {
            "wanted": getattr(state, "keep_awake_wanted", None),
            "held": getattr(state, "keep_awake_held", None),
        },
        # P.107 — the dead-man's switch, surfaced. The loop has written
        # `external_heartbeat_ok` / `_last` to app.state since P.104, and
        # NOTHING read them: the one alert path that survives this machine
        # dying had no status anywhere in the app, so an operator who pasted
        # a ping URL had no way to tell whether it was actually pinging.
        # `ok` is None when no URL is configured — which is the default, and
        # is NOT a failure.
        "external_heartbeat": {
            "ok": getattr(state, "external_heartbeat_ok", None),
            "last": getattr(state, "external_heartbeat_last", None),
        },
        # P.105 C — non-None when this build is reading state redirected by
        # TRA_DATA_DIR / DATABASE_URL. The settings the operator saved
        # (including the LIVE toggle) are NOT the ones in play.
        "state_redirect": getattr(state, "state_redirect_note", None),
        # P.105 D — non-None once the persisted LIVE toggle failed to read.
        # Gate 1 fails closed on that, which is correct; it is not the
        # operator turning LIVE off, and nothing said so.
        "live_toggle_unreadable": getattr(state, "live_toggle_unreadable", None),
        # P.107 — open rows belonging to a mode this app is not running.
        # The UI names the symbols; the count drives the amber reason.
        "cross_mode_open_positions": cross_mode_orphans,
        "internet_ok": internet_ok,
        "internet_last_check": internet_last_check,
        "db_size_mb": db_size_mb,
        # P.77.0 — plain-English broker-health note (None = OK). Set by the
        # PAPER boot probe when the trading account is unusable so the UI can
        # say "broker account unavailable" instead of silently sizing $0.
        "broker_note": getattr(state, "broker_note", None),
        # P.92 — the last wiring self-check (cached; "unknown" before the
        # first run — never a fabricated ok) + the incident ledger's open
        # count. `detail` is capped so the payload stays badge-sized.
        "wiring": {
            "status": wiring.get("status"),
            "gaps": len(_wiring_gaps),
            "acknowledged": len(wiring.get("acknowledged") or []),
            "detail": _wiring_gaps[:5],
            "ts": wiring.get("ts"),
        },
        "open_incidents": open_incidents,
        # P.98 B3 — {ts, kind, current_dd_pct, peak, n_rows, active_level,
        # mode} from the throttle's most recent run_once; None until it runs.
        "drawdown_throttle_last_eval": drawdown_throttle_last_eval,
        # P.98 A4 — {reason_bucket: count} since boot ({} before the first skip).
        "proposal_skips_since_boot": proposal_skips_since_boot,
        # P.98 C — the platform hold ceiling for MULTI_DAY plans, in days,
        # plus the operator toggle that selects it.
        "hold_cap_multi_day_days": hold_cap_multi_day_days,
        "honor_registered_holds_multi_day": honor_registered_holds_multi_day,
    }


def _running_kill_mode(switch: Any, state: Any) -> str:
    """P.101 review 20 (RK19-5) — the mode whose kill the health readers
    explain: the kill switch's own mode, else the configured mode ('' when
    neither is known)."""
    for m in (
        getattr(switch, "mode", None),
        getattr(getattr(state, "settings", None), "mode", None),
    ):
        if isinstance(m, str) and m.strip():
            return m.strip().upper()
    return ""


def _kill_for_mode(row: Any, mode: str) -> dict[str, Any] | None:
    """P.101 review 20 (RK19-5) — THIS mode's kill on a `kill_paused` row:
    the row's own fields when it is stamped for this mode (or is an
    unstamped legacy row, or the mode is unknown); this mode's rider under
    `other_modes` when another mode holds the stamp; None when the row holds
    no kill for this mode. Another mode's reason is never reported as this
    mode's."""
    from app.api.settings import kill_row_applies_to_mode

    if not isinstance(row, dict) or not row.get("killed"):
        return None
    stamp = str(row.get("mode") or "").upper()
    if not mode or not stamp or stamp == mode:
        return {
            "reason": row.get("reason"),
            "ts": row.get("ts"),
            "engaged_by": row.get("engaged_by"),
            "mode": row.get("mode"),
        }
    if not kill_row_applies_to_mode(row, mode):
        return None
    rider = row["other_modes"][mode]
    return {
        "reason": rider.get("reason"),
        "ts": rider.get("ts"),
        "engaged_by": rider.get("engaged_by"),
        "mode": mode,
    }


# P.46.G — decoded kill-reason strings for the UI.
def _decode_kill_reason(reason: str | None) -> str:
    """Convert raw kill reasons to plain-English explanations."""
    if not reason:
        return "Engine paused — reason unknown."
    r = reason.lower()
    if r.startswith("drawdown_kill"):
        # e.g. "drawdown_kill: 1.356"
        try:
            pct = float(reason.split(":", 1)[1]) * 100
            return (
                f"Drawdown throttle hit kill threshold ({pct:.1f}%). "
                f"In p41.6.7+, this uses equity-based math (vs the old "
                f"PnL math that could exceed 100% from small peaks)."
            )
        except (IndexError, ValueError):
            return "Drawdown throttle hit kill threshold."
    if r.startswith("daily_loss_5pct"):
        return "Daily loss reached -5% — all positions flattened."
    if r.startswith("daily_loss_7pct"):
        return "Daily loss reached -7% — 24h lockout engaged."
    if r.startswith("daily_loss_10pct"):
        return "Daily loss reached -10% — 7-day lockout engaged."
    if r == "operator_kill_via_ui":
        return "Operator engaged the kill switch via the UI button."
    if "demo_stuck" in r:
        return "Stuck-state cleared on boot (DEMO sweep)."
    return reason


# P.46.H — drawdown-throttle status block for the dashboard. Returns
# the current persisted state so the UI can render a banner WITHOUT
# the kill switch being engaged (just the sleeves being throttled).
async def _drawdown_throttle_block(request: Request) -> dict[str, Any] | None:
    try:
        repo = request.app.state.engine_state_repo
    except AttributeError:
        return None
    try:
        state = await repo.get("drawdown_throttle_state")
    except Exception:
        return None
    if not isinstance(state, dict) or not state.get("active_level"):
        return None
    return {
        "active_level": state.get("active_level"),
        "engaged_at": state.get("engaged_at"),
        "current_dd_pct": state.get("current_dd_pct"),
        "peak_combined_pnl": state.get("peak_combined_pnl"),
        "override_until_ts": state.get("override_until_ts"),
    }


@router.get("/health/kill-reason")
async def health_kill_reason(request: Request) -> dict[str, Any]:
    """P.46.G — return the persisted kill-switch reason verbatim
    (plus a human-readable decoded message) so the UI can render
    a rich "Why is the kill switch on?" explainer without doing
    audit-log archaeology.

    P.101 review 20 (RK19-5) — the running mode's persisted kill (its stamp
    or its rider), else the running switch's in-memory kill (reason when it
    knows one, ts unknown); `killed: false` only when neither holds a kill.
    Round 19 reported the row's top-level kill, another mode's when this
    kill rode on that mode's row.
    """
    try:
        repo = request.app.state.engine_state_repo
    except AttributeError:
        return {"status": "unwired", "killed": False}
    try:
        row = await repo.get("kill_paused")
    except Exception:
        row = None
    _st = request.app.state
    _sw = getattr(_st, "kill_switch", None) or getattr(
        getattr(_st, "engine", None), "kill", None
    )
    _mode = _running_kill_mode(_sw, _st)
    own = _kill_for_mode(row, _mode)
    if own is None:
        if getattr(_sw, "killed", False) is True:
            _mem = getattr(_sw, "_kill_reason", None)
            _mem = _mem if isinstance(_mem, str) and _mem else None
            return {
                "status": "ok",
                "killed": True,
                "reason": _mem,
                "decoded": _decode_kill_reason(_mem),
                "ts": None,
                "engaged_by": None,
                "mode": _mode or None,
            }
        return {"status": "ok", "killed": False}
    reason = own.get("reason")
    return {
        "status": "ok",
        "killed": True,
        "reason": reason,
        "decoded": _decode_kill_reason(reason),
        "ts": own.get("ts"),
        "engaged_by": own.get("engaged_by"),
        # P.100 review S04 — which mode the kill belongs to (None = legacy).
        "mode": own.get("mode"),
    }


@router.get("/health/breaker")
async def health_breaker(request: Request) -> dict[str, Any]:
    """P.41.E E1 — current daily-loss breaker tier.

    Pre-P.41.E, `DailyLossBreaker.evaluate()` had no caller, so this
    endpoint returned dishonest "OK" forever. After F1 wired the
    periodic evaluator loop, the loop persists `engine_state.breaker_tier`
    each cycle. This endpoint just surfaces it for the dashboard banner.

    Response shape:
        { "status": "ok", "tier": "OK|WARN|PAUSE|FLATTEN|KILL_24H|KILL_7D",
          "loss_pct": -0.0234, "ts": "2026-05-07T..." }

    "status": "no_data" when the loop hasn't run yet (fresh boot, < 5 min uptime).
    """
    try:
        repo = request.app.state.engine_state_repo
    except AttributeError:
        return {"status": "unwired"}
    row = await repo.get("breaker_tier")
    if not isinstance(row, dict) or "tier" not in row:
        return {"status": "no_data"}
    return {
        "status": "ok",
        "tier": row.get("tier", "OK"),
        "loss_pct": float(row.get("loss_pct") or 0.0),
        "ts": row.get("ts"),
    }
