"""P.38 F3 — events.py endpoint regression tests.

Covers:
  - event_router missing → status: "disabled"
  - all retrieval methods raise → status: "error" (not silently ok)
  - happy path with items → status: "ok"
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.api.events import events_recent


def _request_with_router(router):
    """Build the minimum FastAPI-shaped Request for events_recent.

    The endpoint only reads `request.app.state.event_router`; we don't
    need a real Starlette Request. SimpleNamespace mimics the chain.
    """
    state = SimpleNamespace(event_router=router)
    app = SimpleNamespace(state=state)
    return SimpleNamespace(app=app)


@pytest.mark.asyncio
async def test_events_recent_disabled_when_no_router():
    res = await events_recent(_request_with_router(None), limit=5)  # type: ignore[arg-type]
    assert res["status"] == "disabled"
    assert res["items"] == []
    assert "EventRouter" in (res.get("reason") or "")


@pytest.mark.asyncio
async def test_events_recent_returns_error_when_all_methods_raise():
    """P.38 F3 — when event_router exists but every retrieval method
    raises, the endpoint MUST surface `status: "error"` instead of a
    silent empty `ok` (which the frontend would render as a normal
    empty feed).
    """
    class BrokenRouter:
        def recent(self, *_a, **_kw):
            raise RuntimeError("recent broken")

        def snapshot_recent(self, *_a, **_kw):
            raise RuntimeError("snapshot_recent broken")

        def list_recent(self, *_a, **_kw):
            raise RuntimeError("list_recent broken")

    res = await events_recent(_request_with_router(BrokenRouter()), limit=5)  # type: ignore[arg-type]
    assert res["status"] == "error"
    assert res["items"] == []
    assert "RuntimeError" in (res.get("reason") or "")


@pytest.mark.asyncio
async def test_events_recent_happy_path():
    class OkRouter:
        def recent(self, _limit):
            return [
                {
                    "ts": "2026-05-01T14:30:00Z",
                    "source": "edgar",
                    "kind": "8-K",
                    "symbol": "AAPL",
                    "title": "Item 4.02",
                    "url": "https://www.sec.gov/foo",
                },
            ]

    res = await events_recent(_request_with_router(OkRouter()), limit=5)  # type: ignore[arg-type]
    assert res["status"] == "ok"
    assert len(res["items"]) == 1
    assert res["items"][0]["symbol"] == "AAPL"
