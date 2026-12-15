"""P.101 H — the pre-session checklist.

One page (and one INFO push) before the open: is the bot healthy, what's
open, what expires today, how much day-trade room is left, which held names
report earnings soon, what the market regime and VIX are, and when each
strategy and platform event happens today.

Every block is `{ok, data, error}` and never raises: a block that can't be
read says so instead of hiding the rest. It reads only — the one "write" is
the watermark that stops the push repeating, and the acknowledge stamp.

`decide_brief` is pure: weekdays only, from the configured time (08:30 ET
by default) until the close, at most once per ET date, never backfilled for a
day already over, and skipped when the broker clock says the market doesn't
open today. A watermark left in the `sending` state is never resent — a
crash mid-send costs one brief, never produces two.
"""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from typing import Any
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
WATERMARK_KEY = "session_brief_last"
ACK_KEY = "session_brief_ack"
DEFAULT_AT = dtime(8, 30)
EARNINGS_LOOKAHEAD_DAYS = 5
# P.101 review 19 — the earnings lookup walks the held symbols one by one at
# yfinance's 30 s default timeout, with no overall bound; a stalling Yahoo
# held the brief (and its loop) for minutes. Bounded; a timeout is a block
# error like any other.
EARNINGS_TIMEOUT_S = float(os.environ.get("TRA_SESSION_BRIEF_EARNINGS_TIMEOUT_S", "90"))
# P.101 review S1 — a push the server REFUSED (nothing arrived) is retried;
# one that timed out mid-send is not, because it may have arrived.
MAX_SEND_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=5)
_OUTCOME_STATE = {"delivered": "sent", "no_channel": "no_channel",
                  "failed": "send_failed", "unconfirmed": "send_unconfirmed"}


def _block(data: Any = None, *, error: str | None = None) -> dict[str, Any]:
    return {"ok": error is None, "data": data, "error": error}


def brief_enabled() -> bool:
    return os.environ.get("TRA_SESSION_BRIEF_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}


def brief_at() -> dtime:
    raw = os.environ.get("TRA_SESSION_BRIEF_AT", "").strip()
    try:
        hh, mm = raw.split(":")
        return dtime(int(hh), int(mm))
    except (ValueError, TypeError):
        return DEFAULT_AT


# ─────────────────────────── decision (pure) ───────────────────────────


@dataclass(slots=True, frozen=True)
class BriefDecision:
    send: bool
    reason: str
    session_date: date


def decide_brief(
    *,
    now: datetime,
    watermark: dict[str, Any] | None,
    at: dtime = DEFAULT_AT,
    clock: dict[str, Any] | None = None,
) -> BriefDecision:
    now_et = now.astimezone(ET)
    today = now_et.date()
    if now_et.weekday() >= 5:
        return BriefDecision(False, "weekend", today)
    if isinstance(watermark, dict) and str(watermark.get("date")) == today.isoformat():
        st = str(watermark.get("state") or "sent")
        retry = False
        if st == "send_failed" and int(watermark.get("attempts") or 1) < MAX_SEND_ATTEMPTS:
            last = _parse(watermark.get("at"))
            retry = last is None or now - last >= RETRY_AFTER
        if not retry:
            return BriefDecision(False, f"already_{st}", today)
    if now_et.time() < at:
        return BriefDecision(False, "before_send_time", today)
    close = dtime(16, 0)
    if clock and clock.get("source") == "broker":
        nc = clock.get("next_close")
        no = clock.get("next_open")
        try:
            nc_dt = datetime.fromisoformat(nc).astimezone(ET) if nc else None
            no_dt = datetime.fromisoformat(no).astimezone(ET) if no else None
        except ValueError:
            nc_dt = no_dt = None
        if not clock.get("is_open") and (no_dt is None or no_dt.date() != today) \
                and (nc_dt is None or nc_dt.date() != today):
            return BriefDecision(False, "market_closed_today", today)
        if nc_dt is not None and nc_dt.date() == today:
            close = nc_dt.time()
    if now_et.time() >= close:
        return BriefDecision(False, "session_over", today)
    return BriefDecision(True, "due", today)


# ─────────────────────────── blocks ───────────────────────────


def _mode(state: Any) -> str:
    return str(getattr(getattr(state, "settings", None), "mode", "") or "").upper()


async def _health_block(state: Any) -> dict[str, Any]:
    try:
        from app.api.health import build_health_summary

        h = await build_health_summary(state)
    except Exception as e:  # noqa: BLE001
        return _block(error=f"health_unavailable: {type(e).__name__}")
    keep = ("overall", "reasons", "engine_running", "paused", "kill_switch_engaged", "kill_reason_decoded",
            "breaker_tier", "breaker_loss_pct", "strategies_armed", "data_source", "feed_degraded",
            "open_incidents", "idle_reason", "idle_detail", "update_available", "app_version")
    return _block({k: h.get(k) for k in keep})


async def _readiness_block(state: Any, mode: str) -> dict[str, Any]:
    if mode != "LIVE":
        return _block({"applies": False, "note": f"LIVE readiness applies only in LIVE (running {mode or 'unknown'})."})
    try:
        from app.modules.executor.live_readiness import build_live_readiness

        r = await build_live_readiness(state)
    except Exception as e:  # noqa: BLE001
        return _block(error=f"readiness_unavailable: {type(e).__name__}")
    return _block({"applies": True, "connect_ready": r.get("connect_ready"), "orders_ready": r.get("orders_ready"),
                   "blockers": r.get("blockers") or [], "enabled_live_count": r.get("enabled_live_count"),
                   "alerts_ok": (r.get("alerts") or {}).get("ok")})


async def _pdt_block(state: Any, mode: str) -> dict[str, Any]:
    if mode != "LIVE":
        return _block({"applies": False, "note": "The day-trade rule is enforced only on the LIVE account."})
    ex = getattr(state, "executor", None)
    fn = getattr(ex, "pdt_headroom_view", None)
    if fn is None:
        return _block(error="executor_unavailable")
    broker = getattr(ex, "alpaca", None)
    if broker is None:
        return _block(error="broker_unavailable")
    # P.101 review M4 — read the account exactly as the order gate does. The
    # gate refuses every LIVE entry when the account can't be read or shows no
    # equity; the brief used to fall back to the orchestrator's cached equity
    # and report own-book headroom while the gate refused.
    try:
        acct = await broker.get_account()
        equity = float(getattr(acct, "equity", 0.0) or 0.0)
    except Exception as e:  # noqa: BLE001
        return _block({"applies": True, "headroom": None, "block_reason": f"account_read_failed:{type(e).__name__}",
                       "note": "The LIVE account can't be read, so the order gate refuses every LIVE entry."})
    if equity <= 0:
        return _block({"applies": True, "headroom": None, "block_reason": "equity:zero_or_negative",
                       "note": "The LIVE account shows no equity, so the order gate refuses every LIVE entry."})
    try:
        return _block(await fn(acct=acct, equity=equity))
    except Exception as e:  # noqa: BLE001
        return _block(error=f"pdt_unavailable: {type(e).__name__}")


def _parse(ts: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(ts))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


async def _expiring_block(state: Any, *, now: datetime, mode: str = "LIVE") -> dict[str, Any]:
    """Things that stop working within the next 24 hours (or already have).
    The LIVE credentials (quiz, account check, alert channel, overrides) only
    matter in LIVE; the kill flag matters in every broker-backed mode. The
    armed-for-today flag isn't listed — it lapses every midnight by design,
    and the LIVE readiness block already says when it isn't set."""
    items: list[dict[str, Any]] = []
    horizon = now + timedelta(hours=24)
    errors: list[str] = []

    def _add(key: str, label: str, expires: datetime | None, note: str | None = None) -> None:
        if expires is None:
            return
        if expires <= horizon:
            items.append({"key": key, "label": label, "expires_at": expires.isoformat(),
                          "expired": expires <= now, "note": note})

    live = mode == "LIVE"
    try:
        from app.modules.executor.live_trading_lock import QUIZ_VALIDITY_DAYS, quiz_flag_file

        qf = quiz_flag_file()
        if live and qf.exists():
            ts = _parse(qf.read_text().strip())
            if ts is not None:
                _add("quiz", "LIVE quiz pass", ts + timedelta(days=QUIZ_VALIDITY_DAYS))
    except Exception as e:  # noqa: BLE001
        errors.append(f"quiz: {type(e).__name__}")

    es = getattr(state, "engine_state_repo", None)
    if es is not None and live:
        try:
            v = await es.get("live_key_verified")
            at = _parse(v.get("at")) if isinstance(v, dict) else None
            if at is not None:
                _add("account_probe", "LIVE account check", at + timedelta(hours=24),
                     "Press Test connection on the LIVE key to renew it.")
        except Exception as e:  # noqa: BLE001
            errors.append(f"account_probe: {type(e).__name__}")
        try:
            from app.modules.strategies.live_enable import ALERT_MAX_AGE_DAYS

            stamp = await es.get("alert_channel_verified")
            at = _parse(stamp.get("at")) if isinstance(stamp, dict) else None
            if at is not None:
                _add("alert_channel", f"Verified alert channel ({stamp.get('channel')})",
                     at + timedelta(days=ALERT_MAX_AGE_DAYS), "Send a test alert to renew it.")
        except Exception as e:  # noqa: BLE001
            errors.append(f"alert_channel: {type(e).__name__}")
        try:
            from app.modules.strategies.live_enable import LIVE_OVERRIDES_KEY

            ov = await es.get(LIVE_OVERRIDES_KEY)
            for sid, entry in (ov or {}).items() if isinstance(ov, dict) else []:
                if isinstance(entry, dict) and entry.get("enabled"):
                    _add(f"override:{sid}", f"{sid} promotion override", _parse(entry.get("expires_at")))
        except Exception as e:  # noqa: BLE001
            errors.append(f"overrides: {type(e).__name__}")

    try:
        from app.modules.executor.live_trading_lock import LiveTradingLock

        meta = LiveTradingLock.read_kill_flag_meta()
        if meta and not meta.get("expired"):
            until = _parse(meta.get("until"))
            if until is not None:
                items.append({"key": "kill_flag", "label": f"Kill flag ({meta.get('tier') or 'set'})",
                              "expires_at": until.isoformat(), "expired": False,
                              "note": "Orders are refused until this passes or the flag is cleared."})
    except Exception as e:  # noqa: BLE001
        errors.append(f"kill_flag: {type(e).__name__}")

    items.sort(key=lambda i: i["expires_at"])
    return {"ok": not errors, "data": {"items": items}, "error": "; ".join(errors) or None}


async def _positions_block(state: Any, mode: str) -> dict[str, Any]:
    try:
        from app.modules.analytics.own_positions import own_positions_view

        view = await own_positions_view(trades_repo=getattr(state, "trades_repo", None),
                                        broker=getattr(state, "alpaca", None), mode=mode)
    except Exception as e:  # noqa: BLE001
        return _block(error=f"positions_unavailable: {type(e).__name__}")
    d = view.to_dict()
    return {"ok": view.error is None, "data": d, "error": view.error}


async def _earnings_block(state: Any, symbols: list[str], *, now: datetime) -> dict[str, Any]:
    if not symbols:
        return _block({"items": [], "note": "No open positions."})
    yf = getattr(state, "yfinance", None)
    if yf is None or not getattr(yf, "_available", False):
        return _block(error="earnings_calendar_unavailable")
    try:
        rows = await asyncio.wait_for(
            yf.earnings_calendar(symbols), timeout=EARNINGS_TIMEOUT_S
        )
    except TimeoutError:
        return _block(error="earnings_calendar_timeout")
    except Exception as e:  # noqa: BLE001
        return _block(error=f"earnings_calendar_failed: {type(e).__name__}")
    today = now.astimezone(ET).date()
    last = today + timedelta(days=EARNINGS_LOOKAHEAD_DAYS)
    items = []
    for r in rows or []:
        try:
            d = date.fromisoformat(str(r.get("date")))
        except (TypeError, ValueError):
            continue
        if today <= d <= last:
            items.append({"symbol": r.get("symbol"), "date": d.isoformat(), "hour": r.get("hour")})
    items.sort(key=lambda i: (i["date"], i["symbol"] or ""))
    return _block({"items": items, "lookahead_days": EARNINGS_LOOKAHEAD_DAYS,
                   "source": "yfinance (unofficial; may miss dates)"})


def _market_block(state: Any) -> dict[str, Any]:
    try:
        from app.modules.regime.loop import last_vix

        vix = last_vix()
    except Exception:  # noqa: BLE001
        vix = None
    try:
        label = getattr(getattr(state, "regime_history", None), "current", None)
    except Exception:  # noqa: BLE001
        label = None
    return _block({"regime": label, "vix": vix})


def _schedule_block(state: Any, *, now: datetime) -> dict[str, Any]:
    try:
        from app.modules.ops.market_schedule import fixed_events, market_clock_view, strategy_windows

        orch = getattr(state, "orchestrator", None)
        clock = market_clock_view(orch, now=now)
        return _block({"clock": clock, "strategies": strategy_windows(orch), "events": fixed_events(clock, now=now)})
    except Exception as e:  # noqa: BLE001
        return _block(error=f"schedule_unavailable: {type(e).__name__}")


async def build_session_brief(state: Any, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    mode = _mode(state)
    positions = await _positions_block(state, mode)
    held = [p["symbol"] for p in ((positions.get("data") or {}).get("positions") or [])]
    brief = {
        "session_date": now.astimezone(ET).date().isoformat(),
        "generated_at": now.isoformat(),
        "mode": mode or None,
        "blocks": {
            "health": await _health_block(state),
            "readiness": await _readiness_block(state, mode),
            "pdt": await _pdt_block(state, mode),
            "expiring": await _expiring_block(state, now=now, mode=mode),
            "positions": positions,
            "earnings": await _earnings_block(state, held, now=now),
            "market": _market_block(state),
            "schedule": _schedule_block(state, now=now),
        },
    }
    brief["attention"] = attention_lines(brief)
    return brief


def attention_lines(brief: dict[str, Any]) -> list[str]:
    """Plain-English items that need the operator's eyes, most urgent first."""
    b = brief.get("blocks", {})
    out: list[str] = []
    for name, blk in b.items():
        if not blk.get("ok") and blk.get("error"):
            out.append(f"Couldn't read {name}: {blk['error']}")
    h = (b.get("health") or {}).get("data") or {}
    if h.get("kill_switch_engaged"):
        out.append(f"Kill switch is engaged — {h.get('kill_reason_decoded') or 'see Status'}.")
    if h.get("overall") == "red":
        out.append(f"System health is red: {', '.join(h.get('reasons') or []) or 'see Status'}.")
    if h.get("breaker_tier") not in (None, "OK"):
        out.append(f"Daily-loss breaker is at {h.get('breaker_tier')}.")
    if h.get("open_incidents"):
        out.append(f"{h['open_incidents']} open incident(s).")
    r = (b.get("readiness") or {}).get("data") or {}
    if r.get("applies") and not r.get("orders_ready"):
        out.append("LIVE orders are blocked: " + "; ".join(r.get("blockers") or ["see Go LIVE"]))
    p = (b.get("pdt") or {}).get("data") or {}
    reason = str(p.get("block_reason") or "")
    if p.get("applies") and reason.startswith("pdt:no_headroom"):
        out.append("No day-trade room left — intraday LIVE entries will be refused today.")
    elif p.get("applies") and reason.startswith(("account_read_failed", "equity:")):
        # The order gate refuses EVERY LIVE entry on these, not only intraday.
        out.append(f"All LIVE entries are refused right now ({reason}).")
    elif p.get("applies") and reason:
        # P.101 review S3 — any refusal the gate would give, not only a known 0.
        out.append(f"Intraday LIVE entries are refused right now ({reason}).")
    elif p.get("applies") and p.get("headroom") is not None and p["headroom"] < 1:
        out.append("No day-trade room left — intraday LIVE entries will be refused today.")
    for it in ((b.get("expiring") or {}).get("data") or {}).get("items") or []:
        if it.get("key") == "kill_flag" and not it.get("expired"):
            # P.101 review S2 — a kill flag is listed whatever its expiry (it
            # blocks orders now), so "expires within 24h" was false for a
            # 7-day flag.
            until = _parse(it.get("expires_at"))
            when = until.astimezone(ET).strftime("%a %b %d %H:%M ET") if until else "an unknown time"
            out.append(f"{it['label']} is active until {when} — orders are refused.")
            continue
        out.append(f"{it['label']} {'has expired' if it['expired'] else 'expires within 24h'}.")
    pos = (b.get("positions") or {}).get("data") or {}
    if pos.get("n_unpriced"):
        out.append(f"{pos['n_unpriced']} open position(s) have no broker price.")
    for e in ((b.get("earnings") or {}).get("data") or {}).get("items") or []:
        out.append(f"{e['symbol']} reports earnings {e['date']} ({e.get('hour') or 'time unknown'}).")
    return out


def push_text(brief: dict[str, Any]) -> tuple[str, str]:
    """(ASCII title unique per day, body) for the INFO push."""
    title = f"TRA session brief {brief['session_date']}"
    att = brief.get("attention") or []
    pos = ((brief["blocks"].get("positions") or {}).get("data") or {})
    h = ((brief["blocks"].get("health") or {}).get("data") or {})
    lines = [
        f"Mode {brief.get('mode') or '?'} - health {h.get('overall') or 'unknown'} - "
        f"{pos.get('n_priced', 0) + pos.get('n_unpriced', 0)} open position(s).",
    ]
    lines += [f"- {a}" for a in att[:8]] if att else ["Nothing needs attention."]
    return title, "\n".join(lines)


# ─────────────────────────── the once-a-day push ───────────────────────────


async def run_session_brief_once(state: Any, *, now: datetime | None = None) -> str:
    """One loop iteration. Returns the decision reason (or "sent" /
    "send_failed"). The watermark is written as `sending` BEFORE the push and
    `sent` after, so a crash or a restart mid-push never sends twice."""
    now = now or datetime.now(UTC)
    if not brief_enabled():
        return "disabled"
    es = getattr(state, "engine_state_repo", None)
    if es is None:
        return "no_engine_state"
    try:
        watermark = await es.get(WATERMARK_KEY)
    except Exception:  # noqa: BLE001
        return "watermark_unreadable"
    clock = None
    try:
        from app.modules.ops.market_schedule import market_clock_view

        clock = market_clock_view(getattr(state, "orchestrator", None), now=now)
    except Exception:  # noqa: BLE001
        clock = None
    d = decide_brief(now=now, watermark=watermark if isinstance(watermark, dict) else None,
                     at=brief_at(), clock=clock)
    if not d.send:
        return d.reason
    prior_attempts = 0
    if isinstance(watermark, dict) and str(watermark.get("date")) == d.session_date.isoformat():
        prior_attempts = int(watermark.get("attempts") or 1)
    await es.set(WATERMARK_KEY, {"date": d.session_date.isoformat(), "state": "sending", "at": now.isoformat(),
                                 "attempts": prior_attempts})
    brief = await build_session_brief(state, now=now)
    state.session_brief_cache = brief
    sink = getattr(state, "alert_sink", None)
    outcome = "no_channel"
    if sink is not None and hasattr(sink, "session_brief"):
        title, body = push_text(brief)
        try:
            res = await sink.session_brief(title=title, body=body,
                                           fields={"session_date": brief["session_date"],
                                                   "attention": len(brief.get("attention") or [])})
            outcome = res if res in _OUTCOME_STATE else "delivered"
        except Exception:  # noqa: BLE001
            outcome = "failed"
    wm_state = _OUTCOME_STATE[outcome]
    await es.set(WATERMARK_KEY, {"date": d.session_date.isoformat(), "state": wm_state,
                                 "at": now.isoformat(), "attempts": prior_attempts + 1})
    return wm_state
