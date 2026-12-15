"""P.39 — `/api/analytics/equity-curve` endpoint.

Returns the cumulative-realized-P&L time series the PnlHeader
sparkline + EquityChart benchmark overlay consume. Shape matches the
existing `EquityCurvePoint[]` interface in
`frontend/src/lib/hooks/useEquityCurve.ts`:

    [
      { "ts": "2026-05-04T13:30:00+00:00", "bot": 0.0, "spy": 0.0, "qqq": 0.0 },
      { "ts": "2026-05-04T13:35:00+00:00", "bot": 12.4, "spy": 0.0, "qqq": 0.0 },
      ...
    ]

SPY/QQQ benchmark overlays are placeholder zeros until live daily
bars wire in (deferred to a future phase). Cold-boot path returns
[] gracefully — sparkline + chart self-empty-state on `length <= 1`.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request

from app.api.analytics_stats import _window_floor

router = APIRouter(prefix="/api/analytics", tags=["analytics-equity-curve"])


async def _account_equity_series(
    request: Request, window: str
) -> list[dict[str, Any]]:
    """P.56 — the REAL account-equity P&L curve from persisted
    snapshots (`bot = account_equity − baseline`). This is the curve
    the dashboard headline + EquityChart show: it reflects the actual
    broker account over time, not a today-only reconstruction from
    trades (which goes blank after the close / on NULL-pnl trades)."""
    eq_repo = getattr(request.app.state, "equity_curve_repo", None)
    if eq_repo is None:
        return []
    from app.modules.analytics.account_equity import get_or_init_baseline

    # P.91 release review (HIGH) — the baseline belongs to the CURRENT mode;
    # subtracting it from another mode's snapshots draws a profit that never
    # happened. P.103 (P1) — the mode is read ONCE and both the baseline and
    # the rows use it (a switch during the baseline read paired one mode's
    # baseline with the other mode's rows).
    _mode = (
        getattr(getattr(request.app.state, "settings", None), "mode", "") or ""
    ).upper() or None
    baseline = await get_or_init_baseline(
        mode=_mode or "",
        engine_state_repo=getattr(request.app.state, "engine_state_repo", None),
        settings=getattr(request.app.state, "settings", None),
        alpaca=getattr(request.app.state, "alpaca", None),
        # P.91 Batch 5 — an own-key PAPER / any LIVE account seeds its
        # baseline from the broker rather than the $100k config default.
        credential_origin=getattr(request.app.state, "credential_origin", None),
        # P.101 review 20 — never persist a first baseline mid-rebuild.
        persist=not bool(
            getattr(request.app.state, "soft_restart_in_progress", False)
        ),
    )
    floor = _window_floor(window)
    try:
        try:
            rows = await eq_repo.list_recent(limit=5000, mode=_mode)
        except TypeError:
            rows = await eq_repo.list_recent(limit=5000)
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        ae = getattr(r, "account_equity", None)
        if ae is None:  # pre-P.56 rows have no account equity
            continue
        ts = getattr(r, "ts", None)
        if ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        if ts < floor:
            continue
        out.append(
            {
                "ts": ts.isoformat(),
                "bot": round(float(ae) - baseline, 2),
                "spy": 0.0,
                "qqq": 0.0,
            }
        )
    return out


@router.get("/equity-curve")
async def equity_curve(
    request: Request, window: str = "today", series: str = "trades"
) -> list[dict[str, Any]]:
    """Cumulative P&L curve.

    `series="account"` (P.56) → the real account-equity curve from
    persisted snapshots (default for the dashboard headline + chart).
    `series="trades"` (default, back-compat) → cumulative realized P&L
    per closed-trade event in the window.
    """
    if series == "account":
        return await _account_equity_series(request, window)

    repo = getattr(request.app.state, "trades_repo", None)
    if repo is None:
        return []

    floor = _window_floor(window)
    rows = await repo.list_recent(limit=5000)

    # Filter to closed trades inside the window with a usable exit_time.
    points: list[tuple[datetime, float]] = []
    for t in rows:
        if t.status != "CLOSED" or t.pnl is None:
            continue
        ts = t.exit_time or t.entry_time
        if ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        if ts < floor:
            continue
        points.append((ts, float(t.pnl)))

    if not points:
        return []

    points.sort(key=lambda p: p[0])

    # Anchor the curve at 0 at the window floor so the sparkline starts
    # at zero rather than at the first trade's P&L.
    out: list[dict[str, Any]] = [
        {
            "ts": floor.isoformat(),
            "bot": 0.0,
            "spy": 0.0,
            "qqq": 0.0,
        }
    ]
    cum = 0.0
    for ts, pnl in points:
        cum += pnl
        out.append(
            {
                "ts": ts.isoformat(),
                "bot": round(cum, 2),
                "spy": 0.0,
                "qqq": 0.0,
            }
        )
    return out
