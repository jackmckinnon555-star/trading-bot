"""Event-source visibility (P.21.F7).

Surfaces EDGAR + Finnhub event-stream health to the UI so the operator
can tell whether LlmEventStrategy / EarningsShortVolStrategy actually
have inputs flowing. When the router isn't wired (no EDGAR_USER_AGENT
or no Finnhub key), returns a clear "disabled" state instead of 500.

  GET /api/events/health
      → { status, started, queue_size, sources: { edgar: {...}, finnhub: {...} } }
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/events", tags=["events"])


@router.get("/recent")
async def events_recent(request: Request, limit: int = 20) -> dict[str, Any]:
    """P.37 §B4 — recent events buffer for the dashboard's News feed.

    Returns the most-recent events the EventRouter has observed
    (EDGAR 8-K filings + Finnhub news headlines). When EventRouter
    isn't wired, returns `status: "disabled"` so the frontend can
    surface ConnectButtons for Finnhub / Polygon News.
    """
    state = request.app.state
    router_obj = getattr(state, "event_router", None)
    if router_obj is None:
        return {
            "status": "disabled",
            "items": [],
            "reason": (
                "EventRouter not wired. Connect Finnhub in Settings or set "
                "EDGAR_USER_AGENT (in the environment or the .env file) to "
                "see live events."
            ),
        }

    # P.101 C11 — EventRouter.recent() is a bounded read-only copy of what
    # was emitted (it never drains the strategy queue). The old probe for
    # `recent` / `snapshot_recent` / `list_recent` found none of them, so
    # the feed was always empty.
    limit = max(1, min(int(limit), 100))
    try:
        items_raw = list(router_obj.recent(limit))
    except Exception as exc:
        return {
            "status": "error",
            "items": [],
            "reason": f"event_router.recent failed — {type(exc).__name__}: {str(exc)[:120]}",
        }

    items = []
    for ev in items_raw:
        try:
            is_filing = _attr(ev, "accession_number") is not None
            items.append(
                {
                    "ts": _attr(ev, "published_at")
                    or _attr(ev, "filed_at")
                    or _attr(ev, "ts"),
                    "source": "edgar" if is_filing else (_attr(ev, "source") or "unknown"),
                    # P.101 review A12 — filings carry no `kind`; they are not news.
                    "kind": _attr(ev, "kind") or ("filing" if is_filing else "news"),
                    "symbol": _attr(ev, "symbol") or _attr(ev, "ticker"),
                    "title": _attr(ev, "headline")
                    or _attr(ev, "title")
                    or "(untitled)",
                    "url": _attr(ev, "url"),
                }
            )
        except Exception:
            continue
    return {"status": "ok", "items": items}


def _attr(obj: Any, name: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


@router.get("/health")
async def event_health(request: Request) -> dict[str, Any]:
    state = request.app.state
    router_obj = getattr(state, "event_router", None)
    edgar = getattr(state, "edgar", None)
    finnhub = getattr(state, "finnhub", None)
    if router_obj is None:
        return {
            "status": "disabled",
            "reason": (
                "EventRouter not wired. Set EDGAR_USER_AGENT (free; in the "
                "environment or the .env file) and/or add FINNHUB_KEY in "
                "Settings, then restart the engine."
            ),
            "started": False,
            "edgar_wired": edgar is not None,
            "finnhub_wired": finnhub is not None and getattr(finnhub, "available", False),
            "sources": {},
        }
    health = router_obj.health()
    return {
        # P.101 review 19 — a source whose task ended is not "ok".
        "status": "degraded" if health.get("dead_sources") else "ok",
        "edgar_wired": edgar is not None,
        "finnhub_wired": finnhub is not None and getattr(finnhub, "available", False),
        **health,
    }
