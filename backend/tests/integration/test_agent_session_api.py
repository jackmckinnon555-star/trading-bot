"""P.41.A.2 — agent session API endpoints.

Boots the full app with no Anthropic key (so the loop refuses
gracefully); verifies:
  1. POST /api/support/sessions when anthropic missing → ok=false reason
  2. POST /api/support/sessions with stubbed anthropic → session created,
     background task runs to completion, status persisted
  3. GET /api/support/sessions/{id} returns the session + events
  4. GET /api/support/sessions returns the recent list
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def app(monkeypatch, tmp_path):
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    monkeypatch.chdir(tmp_path)

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.lifespan import lifespan as lifespan_cm
    from app.main import create_app

    pre_db = await Database.connect(
        f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    )
    await pre_db.run_pragmas()
    async with pre_db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await pre_db.close()

    app = create_app()
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="DEMO",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    async with lifespan_cm(app):
        yield app


@pytest.mark.asyncio
async def test_post_session_refused_without_anthropic(app):
    """No Anthropic key → endpoint returns ok=false reason."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/support/sessions",
                         json={"request_text": "fix /api/foo"})
    body = r.json()
    assert r.status_code == 200
    assert body["ok"] is False
    assert body["reason"] == "anthropic_not_configured"


@pytest.mark.asyncio
async def test_post_session_runs_loop_to_completion(app):
    """Stub Anthropic with a programmable response. Submit a session;
    poll until status != 'active'; verify summary persisted."""
    @dataclass
    class _Block:
        type: str
        text: str = ""
        id: str = ""
        name: str = ""
        input: dict[str, Any] | None = None

    @dataclass
    class _Usage:
        input_tokens: int = 100
        output_tokens: int = 50
        cache_creation_input_tokens: int = 0
        cache_read_input_tokens: int = 0

    @dataclass
    class _Resp:
        content: list[_Block]
        stop_reason: str = "tool_use"
        usage: _Usage = None

    class FakeAnthropic:
        def __init__(self):
            self._responses = [
                _Resp(
                    content=[_Block(
                        type="tool_use", id="t1",
                        name="finish",
                        input={"status": "fixed", "summary": "done"},
                    )],
                    usage=_Usage(),
                ),
            ]

        @property
        def available(self):
            return True

        async def messages_create_with_tools(self, **kw):
            return self._responses.pop(0) if self._responses else None

    app.state.anthropic = FakeAnthropic()
    app.state.anthropic_client = app.state.anthropic

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.post("/api/support/sessions",
                         json={"request_text": "do the thing"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        sid = body["session_id"]
        assert sid > 0
        assert body["status"] == "started"

        # Poll the session row until finished
        for _ in range(30):
            await asyncio.sleep(0.1)
            r2 = await c.get(f"/api/support/sessions/{sid}")
            assert r2.status_code == 200
            sess = r2.json()["session"]
            if sess["status"] != "active":
                break
        else:
            pytest.fail("session never finished")

        assert sess["status"] == "fixed"
        assert "done" in sess["summary"]
        assert sess["tool_calls_made"] == 1
        # Events list should include session_started + tool_call + tool_result + session_finished
        kinds = [e["kind"] for e in sess["events"]]
        assert "session_started" in kinds
        assert "tool_call" in kinds
        assert "session_finished" in kinds


@pytest.mark.asyncio
async def test_list_sessions_returns_most_recent_first(app):
    """Manually insert two sessions; list returns them ordered by
    started_at desc."""
    repo = app.state.agent_session_repo
    sid1 = await repo.create(request_text="first")
    await asyncio.sleep(0.01)  # ensure ordering
    sid2 = await repo.create(request_text="second")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/support/sessions?limit=5")
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "ok"
    ids = [item["id"] for item in body["items"][:2]]
    # Most-recent-first: sid2 before sid1
    assert ids == [sid2, sid1]
    # Sessions list view drops the (large) events column
    assert "events" not in body["items"][0]


@pytest.mark.asyncio
async def test_get_session_404(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/support/sessions/99999")
    assert r.status_code == 404
