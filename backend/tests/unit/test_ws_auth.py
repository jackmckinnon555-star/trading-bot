"""P.55 — websocket auth under the dashboard password.

Pure-ASGI HTTP middleware never sees websocket scopes, so /ws checks
the same session cookie (browsers send it on a same-origin upgrade)
or a ?token= query param. No password → behavior unchanged.
"""
from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import ws as ws_api
from app.middleware.auth import SESSION_COOKIE, make_session_token

PW = "correct-horse-battery-staple"


class _StubBroadcaster:
    async def add_client(self, ws):
        pass

    async def remove_client(self, ws):
        pass

    async def subscribe(self, ws, topics):
        pass

    async def unsubscribe(self, ws, topics=None):
        pass


def _mk_app(password: str) -> FastAPI:
    app = FastAPI()
    settings = SimpleNamespace(dashboard_password=password, ws_token="")
    app.dependency_overrides[ws_api.get_settings] = lambda: settings
    app.dependency_overrides[ws_api.get_broadcaster] = (
        lambda: _StubBroadcaster()
    )
    app.include_router(ws_api.router)
    return app


def _connects(client: TestClient, **kwargs) -> bool:
    try:
        with client.websocket_connect("/ws", **kwargs) as ws:
            ws.send_json({"type": "PING"})
            ws.receive_text()
            return True
    except Exception:
        return False


def test_ws_open_without_password():
    assert _connects(TestClient(_mk_app("")))


def test_ws_rejected_without_credentials():
    assert not _connects(TestClient(_mk_app(PW)))


def test_ws_accepts_valid_session_cookie():
    client = TestClient(_mk_app(PW))
    client.cookies.set(SESSION_COOKIE, make_session_token(PW))
    assert _connects(client)


def test_ws_accepts_password_token_param():
    client = TestClient(_mk_app(PW))
    try:
        with client.websocket_connect(f"/ws?token={PW}") as ws:
            ws.send_json({"type": "PING"})
            ws.receive_text()
            ok = True
    except Exception:
        ok = False
    assert ok


def test_ws_rejects_bad_cookie():
    client = TestClient(_mk_app(PW))
    client.cookies.set(SESSION_COOKIE, "9999999999.deadbeef")
    assert not _connects(client)
