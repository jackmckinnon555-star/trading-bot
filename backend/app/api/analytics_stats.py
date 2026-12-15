"""Performance-stats endpoints (P.22.2 + P.25).

  GET /api/analytics/stats?strategy={id}&window={today|1w|1m|all}
      → { ...StatsReport... }

  GET /api/analytics/strategy-correlation
      → { matrix: { strat_a: { strat_b: {rho, ci_low, ci_high, n} } } }

  GET /api/analytics/attribution?window={today|1w|1m|all}        (P.25)
      → portfolio P&L decomposition by strategy / regime / reason /
        hour-of-day / daily, plus top-3 winners and losers.

  GET /api/analytics/why?trade_id={id}                            (P.25)
      → surrounding audit-log rows for one trade so the operator can
        see what fired the entry decision.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

import structlog

from app.db.models import AuditLogModel, EquitySnapshotModel, TradeModel
from app.modules.analytics.attribution import build_attribution
from app.modules.analytics.pnl_explainer import explain_trade_pnl

log = structlog.get_logger("api.analytics_stats")
from app.modules.analytics.stats import (
    StatResult,
    build_report,
)

router = APIRouter(prefix="/api/analytics", tags=["analytics-stats"])


def _serialize_stat(s: StatResult) -> dict[str, Any]:
    return asdict(s)


def _window_floor(window: str) -> datetime:
    now = datetime.now(UTC)
    w = (window or "all").lower()
    if w == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if w in {"1w", "week"}:
        return now - timedelta(days=7)
    if w in {"1m", "month"}:
        return now - timedelta(days=30)
    return datetime(1970, 1, 1, tzinfo=UTC)


def _strategy_id_of(t: Any) -> str | None:
    """Extract strategy id from `signal_tags` (orchestrator stamps `strat:<id>`)."""
    tags = t.signal_tags or []
    for tag in tags:
        if isinstance(tag, str) and tag.startswith("strat:"):
            return tag.split(":", 1)[1]
    return None


async def spy_returns_by_date(
    request: Request, first: str, last: str
) -> dict[str, float]:
    """P.101 C9 — SPY close-to-close returns keyed by ISO date, for
    days where BOTH closes exist. Days with no SPY close are absent (never
    0.0): a zero-filled market return drags beta toward zero and lets alpha
    absorb the strategy's whole mean. Empty when yfinance is unavailable."""
    yf = getattr(request.app.state, "yfinance", None)
    if yf is None or not getattr(yf, "_available", False):
        return {}
    try:
        # P.101 review A1 — yfinance counts `lookback_days` back from TODAY, so
        # the window must reach the FIRST trade date from today; sizing it by
        # the trades' own span left an older window with no SPY days at all.
        _today = datetime.now(UTC).date()
        span_days = max(
            7,
            (_today - datetime.fromisoformat(first).date()).days + 7,
        )
        bars = await yf.daily(["SPY"], lookback_days=span_days)
    except Exception:
        return {}
    out: dict[str, float] = {}
    prev_close: float | None = None
    for r in bars.get("SPY", []) or []:
        ts, close = r.get("ts"), r.get("close")
        if ts is None or close is None:
            prev_close = None
            continue
        try:
            close = float(close)
        except (TypeError, ValueError):
            prev_close = None
            continue
        d = ts[:10] if isinstance(ts, str) else str(ts)[:10]
        if prev_close is not None and prev_close > 0:
            out[d] = (close - prev_close) / prev_close
        prev_close = close
    return out


@router.get("/kpis")
async def kpis(request: Request, window: str = "today") -> dict[str, Any]:
    """P.39 — top-strip KPI bag (PnlHeader, QuickRundown, KpiBar).

    Returns the `Kpis` shape that `frontend/src/types/api.ts` already
    types. Pure aggregation over closed trades in the requested
    window — no `equity_curve_snapshots` or external dependencies.

    Response (always 200; empty fields zero out gracefully):
        {trades, wins, losses, win_rate, total_pnl, realized_pnl,
         unrealized_pnl, avg_win, avg_loss, profit_factor, sharpe,
         max_drawdown_pct, avg_slippage_bps}
    """
    repo = getattr(request.app.state, "trades_repo", None)
    if repo is None:
        return _empty_kpis()

    floor = _window_floor(window)
    rows = await repo.list_recent(limit=5000)
    matched: list[Any] = []
    for t in rows:
        if not t.entry_time:
            continue
        et = t.entry_time
        if et.tzinfo is None:
            et = et.replace(tzinfo=UTC)
        if et < floor:
            continue
        matched.append(t)

    closed = [
        t for t in matched
        if t.status == "CLOSED" and t.pnl is not None
    ]
    open_trades = [t for t in matched if t.status == "OPEN"]
    if not closed and not open_trades:
        return _empty_kpis()

    wins = [float(t.pnl) for t in closed if float(t.pnl) > 0]
    losses = [float(t.pnl) for t in closed if float(t.pnl) < 0]
    pnls = [float(t.pnl) for t in closed]
    realized = sum(pnls)
    unrealized = sum(float(t.pnl or 0.0) for t in open_trades)

    win_rate = (len(wins) / len(closed)) if closed else 0.0
    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(losses) / len(losses)) if losses else 0.0
    gross_wins = sum(wins)
    gross_losses_abs = abs(sum(losses))
    if gross_losses_abs > 0:
        pf = gross_wins / gross_losses_abs
    elif gross_wins > 0:
        pf = float("inf")
    else:
        pf = 0.0

    # Trade-level Sharpe: mean / std × sqrt(252). Approximate when
    # trade frequency varies, but matches what the dashboard expects
    # and degrades to 0 with < 2 trades.
    if len(pnls) >= 2:
        mean_pnl = sum(pnls) / len(pnls)
        var = sum((p - mean_pnl) ** 2 for p in pnls) / max(1, len(pnls) - 1)
        std = var ** 0.5
        sharpe = (mean_pnl / std) * (252.0 ** 0.5) if std > 1e-9 else 0.0
    else:
        sharpe = 0.0

    # Cumulative-equity peak-to-trough drawdown as % of peak. Walks
    # closed trades in entry_time order.
    closed_sorted = sorted(
        closed, key=lambda t: t.entry_time or datetime.min.replace(tzinfo=UTC)
    )
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for t in closed_sorted:
        cum += float(t.pnl or 0.0)
        if cum > peak:
            peak = cum
        if peak > 0:
            dd = (peak - cum) / peak
            if dd > max_dd:
                max_dd = dd

    slips = [
        float(t.slippage_bps) for t in closed
        if getattr(t, "slippage_bps", None) is not None
    ]
    avg_slip_bps = (sum(slips) / len(slips)) if slips else 0.0

    return {
        "trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": win_rate,
        "total_pnl": realized + unrealized,
        "realized_pnl": realized,
        "unrealized_pnl": unrealized,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_factor": pf if pf != float("inf") else 999.99,
        "sharpe": sharpe,
        "max_drawdown_pct": max_dd,
        "avg_slippage_bps": avg_slip_bps,
    }


@router.get("/account")
async def account(request: Request) -> dict[str, Any]:
    """P.56 — live broker-account P&L (the dashboard headline source).

    Operator chose "Both": the top shows total account P&L (=equity−
    baseline) as the headline + today's P&L (=equity−last_equity) as a
    secondary stat. Reads the broker account directly (both
    AlpacaClient + DemoBroker implement get_account), so it's real and
    never blank — unlike the today-only trade reconstruction that
    showed 0 with no graph. `available:false` (zeros) when no broker.
    """
    from app.modules.analytics.account_equity import account_snapshot

    snap = await account_snapshot(
        alpaca=getattr(request.app.state, "alpaca", None),
        engine_state_repo=getattr(request.app.state, "engine_state_repo", None),
        settings=getattr(request.app.state, "settings", None),
        trades_repo=getattr(request.app.state, "trades_repo", None),
        baseline_trade_repo=getattr(request.app.state, "baseline_trade_repo", None),
        # P.74 — the last-known-equity fallback source (keeps the header P/L
        # from blanking to $0 on a transient broker/DNS outage).
        equity_curve_repo=getattr(request.app.state, "equity_curve_repo", None),
        # P.91 Batch 5 — mode-keyed baseline; an own-key PAPER / any LIVE
        # account seeds from the broker, not the $100k config default.
        credential_origin=getattr(request.app.state, "credential_origin", None),
        # P.101 review 20 — never persist a first baseline mid-rebuild:
        # soft_restart clears credential_origin and swaps the broker, so a
        # poll then stamped the $100k default over an own-key account.
        persist=not bool(
            getattr(request.app.state, "soft_restart_in_progress", False)
        ),
    )
    # P.90 C12 — the validation book's lifetime figure only counts real-price
    # rows (post P.73 cutover), so the header can label it "since <date>"
    # instead of implying an all-time record. Best-effort: None when unset.
    baseline_since = None
    esr = getattr(request.app.state, "engine_state_repo", None)
    if esr is not None:
        try:
            baseline_since = await esr.get("baseline_real_prices_since")
        except Exception:
            baseline_since = None
    return {
        "available": snap.available,
        "equity": snap.equity,
        "baseline": snap.baseline,
        "total_pnl": snap.total_pnl,
        "today_pnl": snap.today_pnl,
        "open_positions": snap.open_positions,
        # P.65 — the bot's own trading result today (realized closed-trade
        # P&L + open-position unrealized), shown as a second header line.
        "realized_today": snap.realized_today,
        "unrealized_open": snap.unrealized_open,
        "bot_today": snap.bot_today,
        # P.71 — the BASELINE validation-book (VIRTUAL) realized P&L, surfaced
        # separately so the operator's visible shadow-book trades show up (the
        # header P/L used to be blind to them). `combined_today` = real bot +
        # virtual validation book, clearly labeled in the UI.
        "baseline_realized_today": snap.baseline_realized_today,
        "baseline_realized_total": snap.baseline_realized_total,
        "combined_today": snap.combined_today,
        # P.90 C12 — ISO timestamp of the P.73 real-price cutover; the UI
        # renders the validation-book line as "since <date>".
        "baseline_since": baseline_since,
        # P.74 — resilience markers: when the live broker read failed, `stale`
        # is true + `equity_as_of` carries the timestamp of the last-known
        # equity, so the header shows "last known · reconnecting" instead of $0.
        "stale": snap.stale,
        "equity_as_of": snap.equity_as_of,
        "equity_source": snap.equity_source,
        # P.96 D — own-book scoping markers: how many OPEN rows THIS
        # install's book holds (vs the account-wide `open_positions`),
        # and whether the account is the shared built-in paper key (other
        # installs' trades move the equity — the root of the residual).
        "own_open_positions": snap.own_open_positions,
        "shared_key": snap.shared_key,
        # P.98 H — THIS system's own P&L for the header's default view (own
        # book = rows whose source is the current mode). Total = own closes
        # since the baseline anchor + the own book's open P/L now; partial =
        # the open P/L could not be read, so it is closed trades only.
        "own_total_pnl": snap.own_total_pnl,
        "own_realized_since": snap.own_realized_since,
        "own_estimated_since": snap.own_estimated_since,
        "own_unrealized_lifetime": snap.own_unrealized_lifetime,
        "own_total_since": snap.own_total_since,
        "own_total_anchor_source": snap.own_total_anchor_source,
        "own_total_partial": snap.own_total_partial,
        "own_closed_trades_since": snap.own_closed_trades_since,
        "own_unpriced_closed_since": snap.own_unpriced_closed_since,
        "own_estimated_closed_since": snap.own_estimated_closed_since,
        "own_entered_before_since": snap.own_entered_before_since,
        "session_date_et": snap.session_date_et,
        "today_unrealized_basis": snap.today_unrealized_basis,
        "ts": datetime.now(UTC).isoformat(),
    }


@router.get("/own-daily-pnl")
async def own_daily_pnl(request: Request, sessions: int = 20) -> dict[str, Any]:
    """P.98 H — THIS system's realized P&L per US trading day, for the
    header's daily bars.

    Own book = rows whose `source` is the current mode (the P.96 D rule).
    Days are America/New_York trading days; the UI renders each in the
    operator's local time. `sessions` is clamped to 5-60. There is
    deliberately no total field. When the book cannot be read the response
    is `available: false` with a reason, never an error.

    P.99 UPG-2 — the bars know where this system's P/L total counts from
    (the same anchor the header's total reads): days that ended before it
    are `before_anchor`, the day it falls on is split with
    `realized_since_anchor`, and `anchor_utc` / `anchor_source` say which.
    """
    from app.modules.analytics.account_equity import own_book_anchor
    from app.modules.analytics.own_book_daily import (
        build_own_daily_payload,
        clamp_sessions,
        et_midnight_utc_naive,
        recent_weekdays,
    )
    from app.modules.executor import live_trading_lock

    state = request.app.state
    mode = (getattr(getattr(state, "settings", None), "mode", "") or "").upper()
    n = clamp_sessions(sessions)
    today = live_trading_lock.et_today()
    unavailable: dict[str, Any] = {
        "available": False,
        "mode": mode or None,
        "session_date_et": today.isoformat(),
        "sessions": n,
        "anchor_utc": None,
        "anchor_source": None,
        "days": [],
    }
    repo = getattr(state, "trades_repo", None)
    if repo is None or not hasattr(repo, "own_closed_rows_since"):
        return {**unavailable, "reason": "no_trade_store"}
    if not mode:
        return {**unavailable, "reason": "mode_unknown"}
    try:
        start = recent_weekdays(today, n)[0]
        rows = await repo.own_closed_rows_since(
            source=mode, since=et_midnight_utc_naive(start)
        )
    except Exception as e:  # noqa: BLE001
        log.warning("analytics.own_daily_pnl_err", err=str(e))
        return {**unavailable, "reason": "read_failed"}
    anchor, anchor_source = await own_book_anchor(
        getattr(state, "engine_state_repo", None), mode
    )
    return build_own_daily_payload(
        rows,
        today=today,
        sessions=n,
        mode=mode,
        anchor=anchor,
        anchor_source=anchor_source,
    )


@router.post("/account/reset-baseline")
async def reset_account_baseline(request: Request) -> dict[str, Any]:
    """P.65 — rebase the total-P&L baseline to the CURRENT broker equity so
    the headline reads $0 and counts up/down from here ("start from here").

    Operator action; audited. The equity-curve history is preserved (the
    chart re-anchors to the new zero but keeps its shape). 409 when no broker
    is connected; 502 when the broker equity can't be read.
    """
    from app.modules.analytics.account_equity import (
        BrokerModeMismatch,
        account_snapshot,
        reset_baseline,
    )

    state = request.app.state
    alpaca = getattr(state, "alpaca", None)
    if alpaca is None:
        raise HTTPException(
            status_code=409,
            detail="No broker connected — cannot read account equity to reset.",
        )
    try:
        new_baseline = await reset_baseline(
            engine_state_repo=getattr(state, "engine_state_repo", None),
            settings=getattr(state, "settings", None),
            alpaca=alpaca,
        )
    except BrokerModeMismatch as e:
        # P.101 review 20 — no read failed: the broker is another mode's
        # account (a switch still finishing). Say exactly that.
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        raise HTTPException(
            status_code=502, detail=f"Could not read account equity: {e}"
        )

    audit = getattr(state, "audit_logger", None)
    if audit is not None:
        try:
            await audit.record(
                action="ACCOUNT_PNL_BASELINE_RESET",
                user="operator",
                payload={"new_baseline": round(new_baseline, 2)},
            )
        except Exception:
            pass

    snap = await account_snapshot(
        alpaca=alpaca,
        engine_state_repo=getattr(state, "engine_state_repo", None),
        settings=getattr(state, "settings", None),
        trades_repo=getattr(state, "trades_repo", None),
        credential_origin=getattr(state, "credential_origin", None),
    )
    return {
        "ok": True,
        "new_baseline": round(new_baseline, 2),
        "total_pnl": snap.total_pnl,
        "ts": datetime.now(UTC).isoformat(),
    }


def _empty_kpis() -> dict[str, Any]:
    """Zero-valued Kpis shape for cold boot / no-data paths."""
    return {
        "trades": 0,
        "wins": 0,
        "losses": 0,
        "win_rate": 0.0,
        "total_pnl": 0.0,
        "realized_pnl": 0.0,
        "unrealized_pnl": 0.0,
        "avg_win": 0.0,
        "avg_loss": 0.0,
        "profit_factor": 0.0,
        "sharpe": 0.0,
        "max_drawdown_pct": 0.0,
        "avg_slippage_bps": 0.0,
    }


@router.get("/stats")
async def strategy_stats(
    request: Request, strategy: str, window: str = "all", mode: str | None = None
) -> dict[str, Any]:
    repo = getattr(request.app.state, "trades_repo", None)
    if repo is None:
        return {"status": "no_db", "report": None}
    sid = strategy.strip().upper()
    floor = _window_floor(window)
    # P.101 C9 — this system's own book in ONE mode (default: the running
    # mode). One trades table spans DEMO/PAPER/LIVE plus foreign RECONCILED
    # fills; mixing them made a DEMO heartbeat's P&L part of a PAPER stat.
    _mode = (
        mode
        or getattr(getattr(request.app.state, "settings", None), "mode", None)
        or ""
    ).strip().upper()

    # P.101 review A13 — the newest 2000 rows used to be scanned silently,
    # shortening `window=all` on a busy table; the cap is higher and reported.
    _scan_limit = 20000
    rows = await repo.list_recent(limit=_scan_limit + 1)
    hit_cap = len(rows) > _scan_limit
    rows = rows[:_scan_limit]
    # Rows come newest entry first. Older rows were left out only when the
    # cap was hit AND the oldest row scanned is still inside the window; a
    # window the scan fully covers is complete however big the table is.
    truncated = False
    if hit_cap:
        _oldest = getattr(rows[-1], "entry_time", None) if rows else None
        if _oldest is not None and _oldest.tzinfo is None:
            _oldest = _oldest.replace(tzinfo=UTC)
        truncated = _oldest is None or _oldest >= floor
    matched: list[Any] = []
    for t in rows:
        if _strategy_id_of(t) != sid:
            continue
        if _mode and str(getattr(t, "source", "") or "").upper() != _mode:
            continue
        if not t.entry_time:
            continue
        et = t.entry_time
        if et.tzinfo is None:
            et = et.replace(tzinfo=UTC)
        if et < floor:
            continue
        matched.append(t)

    from app.modules.analytics.own_book_daily import is_estimated_exit

    all_closed = [
        t for t in matched
        if t.status == "CLOSED"
        and t.pnl is not None
        and isinstance(t.pnl, (int, float))
    ]
    # P.101 review A2 — the same rows the daily series excludes: a P&L booked
    # from an estimated mark isn't a fill, and an orphan re-adoption says
    # nothing about the strategy. They used to count in n, Sharpe and PSR.
    closed = [
        t for t in all_closed
        if not is_estimated_exit(str(getattr(t, "reason", "") or ""))
        and not str(getattr(t, "reason", "") or "").upper().startswith("ORPHAN_RECOVERED")
    ]
    excluded = {
        "estimated_mark": sum(1 for t in all_closed if is_estimated_exit(str(getattr(t, "reason", "") or ""))),
        "orphan_recovered": sum(
            1 for t in all_closed if str(getattr(t, "reason", "") or "").upper().startswith("ORPHAN_RECOVERED")
        ),
    }
    if len(closed) == 0:
        return {
            "status": "no_data",
            "strategy_id": sid,
            "window": window,
            "n_trades": 0,
            "hint": (
                "No closed trades for this strategy in the selected window. "
                "Stats appear once the bot accumulates closed trades."
            ),
            "excluded": excluded,
            "scan_truncated": truncated,
            "report": None,
        }

    pnls = [float(t.pnl) for t in closed]
    # Per-trade returns scaled by capital — use entry_price * qty as a proxy
    # for notional (we don't store equity-at-entry on the trade row).
    notionals = [
        max(1.0, abs(float(t.entry_price or 0.0) * (t.qty or 1)))
        for t in closed
    ]
    per_trade_returns = [p / n for p, n in zip(pnls, notionals, strict=False)]
    regimes = [t.regime for t in closed]
    # P.101 C9 — daily P&L by the ET date each trade EXITED (realized P&L
    # lands on the exit day, not the entry's UTC date), never zero-filled.
    from app.modules.analytics.stats import (
        capm_alpha,
        capm_verdict,
        daily_pnl_by_et_exit_date,
    )

    by_day = daily_pnl_by_et_exit_date(closed, strategy_of=lambda _t: sid).get(sid, {})
    dates = sorted(d.isoformat() if hasattr(d, "isoformat") else str(d) for d in by_day)
    _key = {(d.isoformat() if hasattr(d, "isoformat") else str(d)): v for d, v in by_day.items()}
    daily = [_key[d] for d in dates]

    report = build_report(
        strategy_id=sid,
        window=window,
        per_trade_pnls=pnls,
        per_trade_returns=per_trade_returns,
        regimes=regimes,
        daily_returns=daily,
        daily_dates=dates,
        benchmark_daily_returns=[],
    )
    # CAPM only on days that have BOTH a strategy P&L and an SPY return.
    spy = await spy_returns_by_date(request, dates[0], dates[-1]) if dates else {}
    paired = [(_key[d], spy[d]) for d in dates if d in spy]
    # P.101 review A3 — under 10 paired days the regression isn't run, and its
    # "0.0 alpha, 0.0 beta, p=1" placeholders were served as measurements.
    a: float | None
    a_p: float | None
    b: float | None
    if len(paired) >= 10:
        a, a_p, b = capm_alpha([p for p, _ in paired], [r for _, r in paired])
        report.capm_alpha, report.capm_alpha_p, report.capm_beta = a, a_p, b
    else:
        a = a_p = b = None
    report.capm_verdict = capm_verdict(a if a is not None else 0.0, a_p if a_p is not None else 1.0, len(paired))

    return {
        "status": "ok",
        "strategy_id": report.strategy_id,
        "window": report.window,
        "n_trades": report.n_trades,
        "sharpe_observed": report.sharpe_observed,
        "sharpe_ci_low": report.sharpe_ci_low,
        "sharpe_ci_high": report.sharpe_ci_high,
        "psr": report.psr,
        "psr_verdict": report.psr_verdict,
        "wilcoxon": _serialize_stat(report.wilcoxon),
        "ljung_box": _serialize_stat(report.ljung_box),
        "jarque_bera": _serialize_stat(report.jarque_bera),
        "regime_pvalues": report.regime_pvalues,
        "capm_alpha": a,
        "capm_alpha_p": a_p,
        "capm_beta": b,
        "capm_verdict": report.capm_verdict,
        "excluded": excluded,
        "scan_truncated": truncated,
        # P.101 C9 — the regression is on daily DOLLAR P&L against SPY's
        # daily fractional return, so alpha is $/day and beta is dollars
        # of daily P&L per a 100% SPY day. Say so.
        "capm_n_days": len(paired),
        "capm_units": {
            "alpha": "usd_per_day",
            "beta": "usd_per_1.0_spy_return",
        },
        "mode": _mode or None,
        "rolling_sharpe": report.rolling_sharpe,
        "rolling_sharpe_dates": report.rolling_sharpe_dates,
    }


# ─────────────────────────── P.25 attribution ───────────────────────────


# Server-side cap so `window=all` on a fat DB stays under 200ms.
_ATTRIBUTION_TRADE_CAP = 5000


@router.get("/attribution")
async def attribution(
    request: Request,
    window: str = "today",
) -> dict[str, Any]:
    """Portfolio-level P&L attribution across the closed-trade list.

    Returns six aggregation cuts (summary, by_strategy, by_regime,
    by_reason, by_hour, daily_series) plus top-3 winners/losers in one
    response. The aggregator is pure (`modules/analytics/attribution`),
    so the only work here is the SQL scan + window filter.
    """
    repo = getattr(request.app.state, "trades_repo", None)
    if repo is None:
        return {"status": "no_db"}

    floor = _window_floor(window)
    rows = await repo.list_recent(limit=_ATTRIBUTION_TRADE_CAP)
    matched: list[Any] = []
    for t in rows:
        if not t.entry_time:
            continue
        et = t.entry_time
        if et.tzinfo is None:
            et = et.replace(tzinfo=UTC)
        if et < floor:
            continue
        matched.append(t)

    payload = build_attribution(matched)
    payload["window"] = window
    return payload


@router.get("/why")
async def why(request: Request, trade_id: int) -> dict[str, Any]:
    """Surrounding context for a single trade (P.25).

    Returns the trade row, its cost-honest fields, and the audit window
    ±60 seconds around `entry_time`. Lazy-loaded by the frontend when
    the operator expands the AUDIT TRAIL block in TradeChartModal.
    """
    db = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=503, detail="db not wired")

    async with db.session() as s:
        trade = await s.get(TradeModel, trade_id)
        if trade is None:
            return {"status": "not_found", "trade_id": trade_id}

        # Audit window: ±60s of entry_time. Cap at 50 entries so a
        # talkative orchestrator can't dump 10K rows on a single fetch.
        et = trade.entry_time
        if et and et.tzinfo is None:
            et = et.replace(tzinfo=UTC)
        audit_rows: list[dict[str, Any]] = []
        if et is not None:
            lo = et - timedelta(seconds=60)
            hi = et + timedelta(seconds=60)
            stmt = (
                select(AuditLogModel)
                .where(AuditLogModel.ts >= lo)
                .where(AuditLogModel.ts <= hi)
                .order_by(AuditLogModel.id.asc())
                .limit(50)
            )
            r = await s.execute(stmt)
            audit_rows = [
                {
                    "id": int(row.id),
                    "ts": row.ts.isoformat() if row.ts else None,
                    "action": row.action,
                    "user": row.user,
                    "payload": row.payload_json or {},
                }
                for row in r.scalars().all()
            ]

    # Surface cost-honest fields explicitly so the frontend doesn't have
    # to re-extract them from the trade object.
    return {
        "status": "ok",
        "trade_id": trade_id,
        "regime_at_entry": trade.regime_at_entry or trade.regime,
        "vol_target_mult": trade.vol_target_mult,
        "expected_edge_dollars": trade.expected_edge_dollars,
        "expected_costs_dollars": trade.expected_costs_dollars,
        "cost_drag_bps": trade.cost_drag_bps,
        "signal_score": trade.signal_score,
        "signal_tags": trade.signal_tags or [],
        "note": trade.note,
        "audit_window": audit_rows,
    }


_WHY_PNL_LLM_CACHE: dict[int, str] = {}


async def _benchmark_move(s, entry_time, exit_time) -> tuple[float | None, float | None]:
    """SPY + QQQ % return over the trade's hold, from the nearest equity
    snapshots at/just-before entry and exit."""
    async def _at(ts):
        stmt = (
            select(EquitySnapshotModel.spy_close, EquitySnapshotModel.qqq_close)
            .where(EquitySnapshotModel.ts <= ts)
            .where(EquitySnapshotModel.spy_close.is_not(None))
            .order_by(EquitySnapshotModel.ts.desc())
            .limit(1)
        )
        row = (await s.execute(stmt)).first()
        return (row[0], row[1]) if row else (None, None)

    spy_e, qqq_e = await _at(entry_time)
    spy_x, qqq_x = await _at(exit_time)
    spy = (spy_x - spy_e) / spy_e if (spy_e and spy_x and spy_e != 0) else None
    qqq = (qqq_x - qqq_e) / qqq_e if (qqq_e and qqq_x and qqq_e != 0) else None
    return spy, qqq


async def _entry_thesis(s, trade) -> str | None:
    """The strategy's rationale at entry — pulled from the
    STRATEGY_TRADE_SUBMITTED audit row near entry, else the signal score."""
    et = trade.entry_time
    if et is not None:
        if et.tzinfo is None:
            et = et.replace(tzinfo=UTC)
        stmt = (
            select(AuditLogModel)
            .where(AuditLogModel.ts >= et - timedelta(seconds=120))
            .where(AuditLogModel.ts <= et + timedelta(seconds=120))
            .order_by(AuditLogModel.id.asc())
            .limit(40)
        )
        sym = (getattr(trade, "symbol", None) or "").upper()
        for row in (await s.execute(stmt)).scalars().all():
            if "STRATEGY_TRADE_SUBMITTED" not in (row.action or ""):
                continue
            p = row.payload_json or {}
            if str(p.get("symbol", "")).upper() != sym:
                continue
            th = p.get("rationale") or p.get("thesis") or p.get("reason")
            if th:
                return str(th)[:300]
    score = getattr(trade, "signal_score", None)
    if score is not None:
        return f"{getattr(trade, 'strategy_id', None) or 'signal'} score {float(score):.2f}"
    return None


@router.get("/why-pnl")
async def why_pnl(request: Request, trade_id: int) -> dict[str, Any]:
    """P.58.D — plain-English "why this trade made / lost money" for the
    click-a-trade panel. Deterministic narrative from the trade's own
    fields + the SPY/QQQ move during the hold; an optional AI paragraph is
    layered on when an Anthropic key is connected."""
    db = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=503, detail="db not wired")

    async with db.session() as s:
        trade = await s.get(TradeModel, trade_id)
        if trade is None:
            return {"status": "not_found", "trade_id": trade_id}
        spy = qqq = None
        if trade.entry_time is not None and trade.exit_time is not None:
            spy, qqq = await _benchmark_move(s, trade.entry_time, trade.exit_time)
        thesis = await _entry_thesis(s, trade)

    exp = explain_trade_pnl(
        trade, spy_move_pct=spy, qqq_move_pct=qqq, entry_thesis=thesis
    )
    out: dict[str, Any] = {
        "status": "ok",
        "trade_id": trade_id,
        "narrative": exp.narrative,
        "drivers": exp.drivers,
        "llm_narrative": None,
    }

    # Optional AI enrichment — only for CLOSED trades, only when a key is
    # wired. Cached per trade_id (a closed trade's outcome never changes).
    anthropic = getattr(request.app.state, "anthropic", None)
    if (
        (trade.status or "").upper() == "CLOSED"
        and anthropic is not None
        and getattr(anthropic, "available", False)
    ):
        if trade_id in _WHY_PNL_LLM_CACHE:
            out["llm_narrative"] = _WHY_PNL_LLM_CACHE[trade_id]
        elif not await llm_feature_allowed(request.app.state, "why_pnl"):
            # P.101 — `why_pnl` spent with no cap and no check.
            out["llm_narrative_status"] = "budget"
        else:
            try:
                raw = await anthropic.synthesize(
                    system_prompt=(
                        "You are a concise trading coach. In 2-3 sentences, "
                        "explain why this trade made or lost money in plain "
                        "English. Focus on what happened to the price relative "
                        "to the entry, stop, and target, and the market "
                        "backdrop. No jargon, no hype, no financial advice."
                    ),
                    user_prompt=(
                        f"Deterministic facts:\n{exp.narrative}\n\n"
                        f"Drivers: {exp.drivers}"
                    ),
                    max_tokens=200,
                    feature="why_pnl",
                    use_cache=False,
                )
                if raw:
                    _WHY_PNL_LLM_CACHE[trade_id] = str(raw).strip()
                    out["llm_narrative"] = _WHY_PNL_LLM_CACHE[trade_id]
            except Exception as e:  # noqa: BLE001 — enrichment is best-effort
                log.warning("why_pnl.llm_err", trade_id=trade_id, err=str(e))

    return out


async def llm_feature_allowed(state: Any, feature: str) -> bool:
    """P.101 — the LLM cost governor's verdict for one feature. An
    unreadable spend record refuses (an unmeasurable budget is not an
    unlimited one); no store wired at all allows."""
    repo = getattr(state, "engine_state_repo", None)
    if repo is None:
        return True
    try:
        spend = await repo.get("llm_spend_daily")
    except Exception:  # noqa: BLE001
        return False
    try:
        from app.modules.strategies.llm_cost_governor import LlmCostGovernor

        d = LlmCostGovernor().decide(
            daily_spend=spend if isinstance(spend, dict) else {}, feature=feature
        )
    except Exception:  # noqa: BLE001
        return False
    return d.action != "DISABLE"


@router.get("/strategy-correlation")
async def strategy_correlation(request: Request) -> dict[str, Any]:
    """Pairwise correlation of strategies' DAILY realized P&L (ET exit date)
    over the days both strategies traded, this mode's own book only, with
    bootstrap 95% CIs.

    P.101 B2 — this used to correlate per-trade P&L lists by POSITION across
    every mode, which measures nothing about whether two strategies win and
    lose together."""
    repo = getattr(request.app.state, "trades_repo", None)
    if repo is None:
        return {"status": "no_db", "matrix": {}}
    from datetime import timedelta

    from app.modules.analytics.stats import (
        aligned_pair_correlations,
        daily_pnl_by_et_exit_date,
    )

    mode = str(getattr(getattr(request.app.state, "settings", None), "mode", "") or "").upper()
    min_days = 10
    window_days = 120
    since = (datetime.now(UTC) - timedelta(days=window_days)).replace(tzinfo=None)
    if mode and hasattr(repo, "own_closed_trades_since"):
        rows = await repo.own_closed_trades_since(source=mode, since=since)
    else:
        rows = await repo.list_recent(limit=2000)
    series = daily_pnl_by_et_exit_date(rows, strategy_of=_strategy_id_of)
    matrix = aligned_pair_correlations(series, min_days=min_days)
    # Keep the cell's `n` key for existing consumers (it now counts DAYS).
    for inner in matrix.values():
        for cell in inner.values():
            cell["n"] = cell.get("n_days", 0.0)
    return {
        "status": "ok",
        "mode": mode or None,
        "basis": "daily realized P&L by ET exit date, over days both strategies traded",
        "window_days": window_days,
        "strategies_with_data": sorted(k for k, v in series.items() if len(v) >= min_days),
        "min_obs": min_days,
        "min_days": min_days,
        "matrix": matrix,
    }


# ─────────────────────────── P.101 G journal review ───────────────────────────


@router.get("/journal-review")
async def journal_review(request: Request, n: int = 20) -> dict[str, Any]:
    """P.101 G — patterns in this system's own recent closed trades (n capped
    at 200). Hypotheses to test, not rules; nothing here changes the engine."""
    from app.modules.analytics.journal_review import build_journal_review

    return await build_journal_review(request.app.state, n=n)


_JOURNAL_NARRATIVE_SYSTEM = (
    "You summarise a trading journal review for its operator. Use ONLY the "
    "numbers provided. Describe the two or three most notable patterns in "
    "plain English, say how many trades each is based on, and frame each as "
    "a hypothesis to test — never as a rule, prediction or recommendation to "
    "trade. No hype. At most 120 words."
)


@router.post("/journal-review/narrative")
async def journal_review_narrative(request: Request, n: int = 20) -> dict[str, Any]:
    """P.101 G — optional AI paragraph over the computed review. Needs an
    Anthropic key and budget under the `journal_review` cap; the review itself
    never needs either."""
    import json as _json

    from fastapi import HTTPException

    from app.modules.analytics.journal_review import build_journal_review

    state = request.app.state
    anthropic = getattr(state, "anthropic", None)
    if anthropic is None or not getattr(anthropic, "available", False):
        raise HTTPException(status_code=503, detail="Needs an Anthropic key (Settings → Credentials).")
    if not await llm_feature_allowed(state, "journal_review"):
        raise HTTPException(status_code=429, detail="The journal-review AI budget for this period is spent.")
    review = await build_journal_review(state, n=n)
    if review.get("status") != "ok":
        raise HTTPException(status_code=409, detail=review.get("reason") or "No closed trades to review.")
    facts = {k: review[k] for k in ("n_trades", "excluded", "min_n", "summary", "findings", "missed_opportunities")}
    try:
        raw = await anthropic.synthesize(
            system_prompt=_JOURNAL_NARRATIVE_SYSTEM,
            user_prompt=_json.dumps(facts, default=str)[:12000],
            max_tokens=260,
            feature="journal_review",
            use_cache=False,
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"AI summary failed: {type(e).__name__}") from e
    return {
        "status": "ok",
        "narrative": str(raw or "").strip() or None,
        "label": "AI summary of the numbers above — hypotheses, not rules.",
        "n_trades": review["n_trades"],
    }
