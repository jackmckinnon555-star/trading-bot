"""Upcoming-earnings calendar surface (P.21.F9).

Lets the operator see the next ~14 days of earnings reports so they
have context for EarningsShortVolStrategy. Wraps Finnhub's
`/calendar/earnings` and degrades gracefully when no Finnhub key is
configured.

  GET /api/earnings/upcoming?days=14
      → { status, items: [{symbol, date, hour, eps_estimate, revenue_estimate}, ...] }
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/earnings", tags=["earnings"])


@router.get("/upcoming")
async def upcoming(request: Request, days: int = 14) -> dict[str, Any]:
    finnhub = getattr(request.app.state, "finnhub", None)
    if finnhub is None or not getattr(finnhub, "_enabled", False):
        return {
            "status": "disabled",
            "reason": (
                "FinnhubClient not wired or no FINNHUB_KEY set. Add the key in "
                "Settings (⚙) and restart the engine."
            ),
            "items": [],
        }
    days = max(1, min(60, int(days)))
    today = date.today()
    end = today + timedelta(days=days)
    try:
        rows = await finnhub.earnings_calendar(
            from_date=today.isoformat(), to_date=end.isoformat()
        )
    except Exception as e:
        return {"status": "error", "reason": str(e), "items": []}

    items = []
    for r in rows or []:
        items.append({
            "symbol": str(r.get("symbol", "")).upper(),
            "date": r.get("date"),
            "hour": r.get("hour"),  # "bmo" | "amc" | "dmh"
            "eps_estimate": r.get("epsEstimate"),
            "eps_actual": r.get("epsActual"),
            "revenue_estimate": r.get("revenueEstimate"),
            "year": r.get("year"),
            "quarter": r.get("quarter"),
        })
    items.sort(key=lambda x: (x["date"] or "", x["symbol"]))
    return {"status": "ok", "items": items}
