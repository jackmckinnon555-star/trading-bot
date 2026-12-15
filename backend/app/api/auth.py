"""P.55 — dashboard login endpoints (cloud deploys).

POST /api/auth/login {password} → sets the HMAC-signed session cookie
POST /api/auth/logout           → clears it
GET  /api/auth/status           → {auth_required, authenticated}

All three are exempt from DashboardAuthMiddleware (the login surface
itself). Login attempts are rate-limited per client IP (5/minute) so
the password can't be brute-forced at line speed; comparisons are
constant-time. With no password configured (the local desktop app)
status reports auth_required=false and login is a 404-equivalent
no-op (400, "auth is not enabled").
"""
from __future__ import annotations

import hmac
import time
from collections import deque

import structlog
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.middleware.auth import (
    SESSION_COOKIE,
    SESSION_TTL_S,
    make_session_token,
    request_is_authenticated,
)

log = structlog.get_logger("api.auth")
router = APIRouter(prefix="/api/auth", tags=["auth"])

LOGIN_ATTEMPTS_PER_MINUTE = 5
# ip → recent attempt timestamps (monotonic). In-memory: a process
# restart resets it, which is fine for a brute-force throttle.
_login_attempts: dict[str, deque[float]] = {}


def _rate_limited(ip: str) -> bool:
    now = time.monotonic()
    bucket = _login_attempts.setdefault(ip, deque())
    while bucket and now - bucket[0] > 60.0:
        bucket.popleft()
    if len(bucket) >= LOGIN_ATTEMPTS_PER_MINUTE:
        return True
    bucket.append(now)
    return False


def _password(request: Request) -> str:
    settings = getattr(request.app.state, "settings", None)
    return getattr(settings, "dashboard_password", "") or ""


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


class LoginBody(BaseModel):
    password: str


@router.post("/login")
async def login(request: Request, body: LoginBody) -> Response:
    password = _password(request)
    if not password:
        return JSONResponse(
            status_code=400,
            content={"detail": "auth is not enabled on this server"},
        )
    ip = _client_ip(request)
    if _rate_limited(ip):
        log.warning("auth.login_rate_limited", ip=ip)
        return JSONResponse(
            status_code=429,
            content={"detail": "too many attempts — wait a minute"},
        )
    if not hmac.compare_digest(body.password, password):
        log.warning("auth.login_failed", ip=ip)
        return JSONResponse(
            status_code=401, content={"detail": "wrong password"}
        )
    token = make_session_token(password)
    resp = JSONResponse(content={"ok": True})
    # `Secure` only behind an HTTPS proxy — a bare-HTTP LAN deploy
    # would otherwise never send the cookie back.
    secure = (
        request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    resp.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL_S,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
    log.info("auth.login_ok", ip=ip)
    return resp


@router.post("/logout")
async def logout() -> Response:
    resp = JSONResponse(content={"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@router.get("/status")
async def status(request: Request) -> dict:
    password = _password(request)
    return {
        "auth_required": bool(password),
        "authenticated": request_is_authenticated(request.scope, password),
    }
