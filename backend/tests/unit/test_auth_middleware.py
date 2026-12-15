"""P.55 — DashboardAuthMiddleware + /api/auth endpoints.

Auth is OFF by default (empty `dashboard_password`) so the local
desktop app is untouched; setting TRA_DASHBOARD_PASSWORD (cloud
deploys) turns every /api/* request into 401 until the operator logs
in (HMAC-signed HttpOnly session cookie) or sends a Bearer header.
Exempt: OPTIONS preflight, exact /api/health (LB probe), /api/auth/*.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import auth as auth_api
from app.middleware.auth import (
    DashboardAuthMiddleware,
    make_session_token,
)


def _mk_app(password: str) -> FastAPI:
    settings = SimpleNamespace(dashboard_password=password, ws_token="")
    app = FastAPI()
    app.state.settings = settings

    @app.get("/api/dummy")
    async def dummy():
        return {"ok": True}

    @app.get("/api/health")
    async def health():
        return {"status": "OK"}

    @app.get("/")
    async def spa_root():
        return {"spa": True}

    app.include_router(auth_api.router)
    app.add_middleware(DashboardAuthMiddleware, settings=settings)
    return app


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    auth_api._login_attempts.clear()
    yield
    auth_api._login_attempts.clear()


# ── auth OFF (the desktop default) ──────────────────────────────────

def test_no_password_everything_open():
    c = TestClient(_mk_app(""))
    assert c.get("/api/dummy").status_code == 200
    st = c.get("/api/auth/status").json()
    assert st == {"auth_required": False, "authenticated": True}


# ── auth ON ──────────────────────────────────────────────────────────

PW = "correct-horse-battery-staple"


def test_protected_route_401_without_login():
    c = TestClient(_mk_app(PW))
    r = c.get("/api/dummy")
    assert r.status_code == 401


def test_health_exact_and_spa_and_options_exempt():
    c = TestClient(_mk_app(PW))
    assert c.get("/api/health").status_code == 200
    assert c.get("/").status_code == 200  # SPA shell open (login screen)
    assert c.options("/api/dummy").status_code != 401  # CORS preflight


def test_shutdown_endpoint_is_password_protected():
    """P.78.A2 — the new POST /api/control/shutdown must sit BEHIND auth
    (it is not in the exempt list): with a password set, an unauthenticated
    quit attempt is rejected by the middleware before any handler runs."""
    c = TestClient(_mk_app(PW))
    r = c.post("/api/control/shutdown", json={"confirm": "QUIT"})
    assert r.status_code == 401


def test_login_sets_cookie_and_grants_access():
    c = TestClient(_mk_app(PW))
    r = c.post("/api/auth/login", json={"password": PW})
    assert r.status_code == 200
    assert "tra_session" in c.cookies
    assert c.get("/api/dummy").status_code == 200
    st = c.get("/api/auth/status").json()
    assert st == {"auth_required": True, "authenticated": True}


def test_wrong_password_401_and_no_cookie():
    c = TestClient(_mk_app(PW))
    r = c.post("/api/auth/login", json={"password": "nope"})
    assert r.status_code == 401
    assert c.get("/api/dummy").status_code == 401


def test_bearer_header_accepted():
    c = TestClient(_mk_app(PW))
    r = c.get("/api/dummy", headers={"Authorization": f"Bearer {PW}"})
    assert r.status_code == 200
    r = c.get("/api/dummy", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401


def test_tampered_cookie_rejected():
    c = TestClient(_mk_app(PW))
    c.cookies.set("tra_session", "9999999999.deadbeef")
    assert c.get("/api/dummy").status_code == 401


def test_expired_token_rejected():
    c = TestClient(_mk_app(PW))
    expired = make_session_token(PW, ttl_s=-10)
    c.cookies.set("tra_session", expired)
    assert c.get("/api/dummy").status_code == 401


def test_logout_clears_session():
    c = TestClient(_mk_app(PW))
    c.post("/api/auth/login", json={"password": PW})
    assert c.get("/api/dummy").status_code == 200
    c.post("/api/auth/logout")
    assert c.get("/api/dummy").status_code == 401


def test_login_rate_limited_429_on_sixth_attempt():
    c = TestClient(_mk_app(PW))
    for _ in range(5):
        assert (
            c.post("/api/auth/login", json={"password": "bad"}).status_code
            == 401
        )
    assert (
        c.post("/api/auth/login", json={"password": "bad"}).status_code == 429
    )
