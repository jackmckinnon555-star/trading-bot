"""P.101 G — a review of this system's own recent closed trades.

It looks for patterns worth TESTING — how trades exit, re-entering a name the
same day it stopped out, what happens right after a loss, hold time, time of
day, streaks, per-strategy results, execution slippage — and it shows every
count, suppressing any statistic built on fewer than MIN_N trades.

These are hypotheses to pre-register in docs/RESEARCH_LOG.md, never rules:
nothing here writes a parameter, parks a proposal or changes what the engine
does (a structural test pins that).

Scope: `trades.source == mode`, exits since the mode's P/L anchor. Estimated
marks (`_EST`) and orphan re-adoptions are counted separately and kept out of
every statistic — they don't describe a strategy's decisions.
"""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.modules.analytics.own_book_daily import et_session_date, is_estimated_exit

ET = ZoneInfo("America/New_York")
MIN_N = 5
MAX_N = 200
SKIP_SCAN_LIMIT = 20000
HEADER = "Hypotheses to pre-register in docs/RESEARCH_LOG.md — not rules."
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
HOLD_BUCKETS = (
    ("< 30 min", 0, 1800),
    ("30 min – 2 h", 1800, 7200),
    ("2 h – 1 day", 7200, 86400),
    ("1 – 5 days", 86400, 5 * 86400),
    ("> 5 days", 5 * 86400, float("inf")),
)


def _aware(ts: datetime) -> datetime:
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts


def _sid(t: Any) -> str:
    for tag in getattr(t, "signal_tags", None) or []:
        if isinstance(tag, str) and tag.startswith("strat:"):
            return tag.split(":", 1)[1]
    return "(untagged)"


def _stats(pnls: list[float]) -> dict[str, Any]:
    """n always; win rate / average / total only at n ≥ MIN_N."""
    n = len(pnls)
    out: dict[str, Any] = {"n": n, "suppressed": n < MIN_N}
    if n < MIN_N:
        out.update(win_rate=None, avg_pnl=None, total_pnl=None)
        return out
    out.update(
        win_rate=round(sum(1 for p in pnls if p > 0) / n, 3),
        avg_pnl=round(statistics.fmean(pnls), 2),
        total_pnl=round(sum(pnls), 2),
    )
    return out


def _classify_reason(reason: str | None) -> str:
    r = (reason or "").upper()
    if "TARGET" in r:
        return "target"
    if "STOP" in r:
        return "stop"
    if "MAX_HOLD" in r or "TIME" in r or "EOD" in r:
        return "time limit"
    if "KILL" in r or "FLATTEN" in r or "BREAKER" in r:
        return "risk control"
    if "MANUAL" in r or "CLOSE" in r:
        return "closed by operator / engine"
    return "other"


def _median(vals: list[float]) -> dict[str, Any]:
    n = len(vals)
    return {"n": n, "median_bps": round(statistics.median(vals), 2) if n >= MIN_N else None,
            "suppressed": n < MIN_N}


def review_trades(trades: list[Any], *, skipped_rows: list[Any] | None = None, mode: str = "") -> dict[str, Any]:
    """Pure: `trades` are closed own-book rows (any order)."""
    closed = [t for t in trades if getattr(t, "exit_time", None) is not None and getattr(t, "pnl", None) is not None]
    excluded = Counter()
    usable: list[Any] = []
    for t in closed:
        reason = str(getattr(t, "reason", "") or "")
        if is_estimated_exit(reason):
            excluded["estimated_mark"] += 1
        elif reason.upper().startswith("ORPHAN_RECOVERED"):
            excluded["orphan_recovered"] += 1
        else:
            usable.append(t)
    usable.sort(key=lambda t: _aware(t.entry_time))
    pnls = [float(t.pnl) for t in usable]
    findings: list[dict[str, Any]] = []

    # 1. how trades exit
    by_reason: dict[str, list[float]] = defaultdict(list)
    for t in usable:
        by_reason[_classify_reason(t.reason)].append(float(t.pnl))
    findings.append({"key": "exit_mix", "title": "How trades exit",
                     "rows": [{"label": k, **_stats(v)} for k, v in sorted(by_reason.items(), key=lambda kv: -len(kv[1]))]})

    # 2. re-entering a name the same day it stopped out
    last_stop_day: dict[str, Any] = {}
    reentries: list[float] = []
    others: list[float] = []
    for t in sorted(usable, key=lambda t: _aware(t.entry_time)):
        day = et_session_date(t.entry_time)
        key = t.symbol
        prior = last_stop_day.get(key)
        if prior is not None and prior[0] == day and _aware(prior[1]) <= _aware(t.entry_time):
            reentries.append(float(t.pnl))
        else:
            others.append(float(t.pnl))
        if _classify_reason(t.reason) == "stop":
            last_stop_day[key] = (et_session_date(t.exit_time), t.exit_time)
    findings.append({"key": "same_day_reentry", "title": "Re-entering a symbol the same day it stopped out",
                     "rows": [{"label": "re-entries", **_stats(reentries)}, {"label": "all other trades", **_stats(others)}]})

    # 3. the trade right after a loss
    after_loss = [float(usable[i].pnl) for i in range(1, len(usable)) if float(usable[i - 1].pnl) < 0]
    findings.append({"key": "after_loss", "title": "The next trade after a loss",
                     "rows": [{"label": "after a loss", **_stats(after_loss)}, {"label": "all trades", **_stats(pnls)}]})

    # 4. hold time
    hold_rows = []
    for label, lo, hi in HOLD_BUCKETS:
        vals = [float(t.pnl) for t in usable
                if lo <= (_aware(t.exit_time) - _aware(t.entry_time)).total_seconds() < hi]
        hold_rows.append({"label": label, **_stats(vals)})
    findings.append({"key": "hold_time", "title": "Hold time", "rows": hold_rows})

    # 5. time of day / weekday (by entry, ET)
    by_hour: dict[int, list[float]] = defaultdict(list)
    by_wd: dict[int, list[float]] = defaultdict(list)
    for t in usable:
        e = _aware(t.entry_time).astimezone(ET)
        by_hour[e.hour].append(float(t.pnl))
        by_wd[e.weekday()].append(float(t.pnl))
    findings.append({"key": "entry_hour", "title": "Entry hour (ET)", "basis": "entry time",
                     "rows": [{"label": f"{h:02d}:00", **_stats(v)} for h, v in sorted(by_hour.items())]})
    findings.append({"key": "entry_weekday", "title": "Entry weekday", "basis": "entry time",
                     "rows": [{"label": WEEKDAYS[d], **_stats(v)} for d, v in sorted(by_wd.items())]})

    # 6. streaks
    longest_win = longest_loss = cur = 0
    cur_sign = 0
    for p in pnls:
        # P.101 review A10 — a breakeven trade is neither a win nor a loss; it
        # ends a streak instead of extending a losing one.
        s = 1 if p > 0 else (-1 if p < 0 else 0)
        if s == 0:
            cur, cur_sign = 0, 0
            continue
        cur = cur + 1 if s == cur_sign else 1
        cur_sign = s
        if s > 0:
            longest_win = max(longest_win, cur)
        else:
            longest_loss = max(longest_loss, cur)
    findings.append({"key": "streaks", "title": "Streaks", "n": len(pnls),
                     "longest_winning": longest_win, "longest_losing": longest_loss,
                     "breakeven": sum(1 for p in pnls if p == 0),
                     "current": ({"length": cur, "kind": "winning" if cur_sign > 0 else "losing"}
                                 if pnls and cur_sign != 0 else None)})

    # 7. per strategy
    by_sid: dict[str, list[float]] = defaultdict(list)
    for t in usable:
        by_sid[_sid(t)].append(float(t.pnl))
    findings.append({"key": "per_strategy", "title": "By strategy",
                     "rows": [{"label": k, **_stats(v)} for k, v in sorted(by_sid.items(), key=lambda kv: -len(kv[1]))]})

    # 8. slippage — entry, exit and round trip measured separately
    def _vals(attr: str) -> list[float]:
        return [float(getattr(t, attr)) for t in usable if getattr(t, attr, None) is not None]

    findings.append({"key": "slippage", "title": "Execution slippage (adverse = positive bps)",
                     "entry": _median(_vals("slippage_bps")), "exit": _median(_vals("exit_slippage_bps")),
                     "round_trip": _median(_vals("realized_slippage_bps_round_trip"))})

    # 9. the operator's own notes, verbatim
    notes = [{"trade_id": t.id, "symbol": t.symbol, "exit_date": et_session_date(t.exit_time).isoformat(),
              "pnl": round(float(t.pnl), 2), "note": t.note}
             for t in reversed(usable) if (getattr(t, "note", None) or "").strip()][:20]

    # 10. what drove the three worst trades
    worst = []
    try:
        from app.modules.analytics.pnl_explainer import explain_trade_pnl

        for t in sorted(usable, key=lambda t: float(t.pnl))[:3]:
            exp = explain_trade_pnl(t)
            worst.append({"trade_id": t.id, "symbol": t.symbol, "pnl": round(float(t.pnl), 2),
                          "narrative": exp.narrative, "drivers": exp.drivers})
    except Exception:  # noqa: BLE001
        worst = []

    return {
        "header": HEADER,
        "mode": mode or None,
        "n_trades": len(usable),
        "excluded": dict(excluded),
        "min_n": MIN_N,
        "summary": _stats(pnls),
        "findings": findings,
        "notes": notes,
        "worst_trades": worst,
        "missed_opportunities": missed_opportunities(skipped_rows or [], mode=mode,
                                                     since=_aware(usable[0].entry_time) if usable else None),
    }


def missed_opportunities(rows: list[Any], *, mode: str, since: datetime | None) -> dict[str, Any]:
    """Skipped proposals over the same window, deduped by (strategy, symbol,
    side, ET day). Counts only — what a skipped trade WOULD have made is not
    known, so no counterfactual is shown."""
    seen: set[tuple] = set()
    by_reason: Counter = Counter()
    other_mode = 0
    since = _aware(since) if since is not None else None
    for r in rows:
        ts = getattr(r, "ts", None)
        if ts is None or (since is not None and _aware(ts) < since):
            continue
        p = getattr(r, "payload_json", None) or {}
        payload = p.get("payload", p) if isinstance(p, dict) else {}
        row_mode = str(payload.get("mode") or "").upper()
        if row_mode and mode and row_mode != mode:
            other_mode += 1
            continue
        key = (payload.get("strategy_id"), payload.get("symbol"), payload.get("side"), et_session_date(ts))
        if key in seen:
            continue
        seen.add(key)
        reason = str(payload.get("reason") or "unknown").split(":")[0]
        by_reason[reason] += 1
    return {
        "n": sum(by_reason.values()),
        "by_reason": [{"reason": k, "n": v} for k, v in by_reason.most_common()],
        "other_mode_rows": other_mode,
        "counterfactual": None,
        "note": "Counted once per strategy, symbol, side and day. What they would have made is unknown.",
    }


async def build_journal_review(state: Any, *, n: int = 20) -> dict[str, Any]:
    n = max(1, min(int(n), MAX_N))
    mode = str(getattr(getattr(state, "settings", None), "mode", "") or "").upper()
    repo = getattr(state, "trades_repo", None)
    if repo is None or not mode:
        return {"status": "unavailable", "header": HEADER, "reason": "The trade book isn't available."}
    from app.modules.analytics.account_equity import own_book_anchor

    try:
        anchor_at, anchor_label = await own_book_anchor(getattr(state, "engine_state_repo", None), mode)
    except Exception:  # noqa: BLE001
        anchor_at, anchor_label = None, "all_time"
    if mode == "LIVE" and anchor_at is None:
        return {"status": "anchor_missing", "header": HEADER, "mode": mode,
                "reason": "No LIVE P/L starting point is recorded yet, so there is no own-book window to review."}
    try:
        rows = await repo.own_closed_trades_since(source=mode, since=anchor_at)
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "header": HEADER, "reason": f"trades_read_failed: {type(e).__name__}"}
    recent = list(rows)[-n:]
    skipped: list[Any] = []
    skipped_truncated = False
    audit = getattr(state, "audit_repo", None)
    if audit is not None and recent:
        # P.101 review A7 — read the skips for the trades' OWN window (every
        # skip is audited, so the newest 2000 rows could cover only hours) and
        # say when the cap still bound.
        first_entry = next((_aware(t.entry_time) for t in recent if getattr(t, "entry_time", None)), None)
        try:
            try:
                skipped = await audit.filter(actions=["STRATEGY_PROPOSAL_SKIPPED"], limit=SKIP_SCAN_LIMIT,
                                             since=first_entry)
            except TypeError:  # a repo without `since`
                skipped = await audit.filter(actions=["STRATEGY_PROPOSAL_SKIPPED"], limit=SKIP_SCAN_LIMIT)
            skipped_truncated = len(skipped) >= SKIP_SCAN_LIMIT
        except Exception:  # noqa: BLE001
            skipped = []
    out = review_trades(recent, skipped_rows=skipped, mode=mode)
    if isinstance(out.get("missed_opportunities"), dict):
        out["missed_opportunities"]["truncated"] = skipped_truncated
    out.update(status="ok" if recent else "no_trades", requested_n=n,
               anchor={"at": anchor_at.isoformat() if anchor_at else None, "label": anchor_label})
    return out
