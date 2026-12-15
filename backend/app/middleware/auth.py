"""P.55 — dashboard password auth (default OFF).

The local desktop app binds 127.0.0.1 with no password configured —
this middleware passes EVERYTHING through untouched there (pinned by
test_auth_middleware.py::test_no_password_everything_open). Cloud
deploys set TRA_DASHBOARD_PASSWORD, which turns every /api/* request
into 401 until the operator logs in (POST /api/auth/login sets an
HMAC-signed, expiring, HttpOnly session cookie) or sends
`Authorization: Bearer <password>`.

Exempt even when auth is ON:
  - anything NOT under /api (the SPA shell + assets — the login
    screen needs them; they contain no data)
  - OPTIONS (CORS preflight carries no credentials)
  - exact /api/health (load-balancer / container healthcheck probe)
  - /api/auth/* (the login surface itself)

Session token: `<exp_unix>.<hmac_sha256_hex(secret, exp_unix)>` where
secret = sha256("tra-session-v1:" + password). Stdlib-only, stateless
(no server-side session store), constant-time compares throughout.
Rotating the password invalidates every outstanding token. The
websocket endpoint (api/ws.py) validates the same cookie — pure-ASGI
HTTP middleware never sees websocket scopes.

Registered LAST in main.py → runs FIRST (outermost), so unauthorized
401s never reach ErrorCaptureMiddleware (which would spam the support
agent's inbox with every pre-login poll).
"""
from __future__ import annotations

import hashlib
import hmac
import time

from starlette.types import ASGIApp, Receive, Scope, Send

SESSION_COOKIE = "tra_session"
SESSION_TTL_S = 7 * 24 * 3600  # 7 days


def _session_secret(password: str) -> bytes:
    return hashlib.sha256(b"tra-session-v1:" + password.encode()).digest()


def make_session_token(
    password: str, *, ttl_s: int = SESSION_TTL_S
) -> str:
    exp = int(time.time()) + int(ttl_s)
    sig = hmac.new(
        _session_secret(password), str(exp).encode(), hashlib.sha256
    ).hexdigest()
    return f"{exp}.{sig}"


def verify_session_token(password: str, token: str) -> bool:
    try:
        exp_str, sig = token.split(".", 1)
        exp = int(exp_str)
    except (ValueError, AttributeError):
        return False
    if exp < time.time():
        return False
    expected = hmac.new(
        _session_secret(password), exp_str.encode(), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, sig)


def _cookie_from_scope(scope: Scope, name: str) -> str | None:
    for key, value in scope.get("headers") or []:
        if key == b"cookie":
            for part in value.decode("latin-1").split(";"):
                k, _, v = part.strip().partition("=")
                if k == name:
                    return v
    return None


def _bearer_from_scope(scope: Scope) -> str | None:
    for key, value in scope.get("headers") or []:
        if key == b"authorization":
            text = value.decode("latin-1")
            if text.lower().startswith("bearer "):
                return text[7:]
    return None


def request_is_authenticated(scope: Scope, password: str) -> bool:
    """Cookie-or-bearer check shared by the middleware, the websocket
    endpoint, and /api/auth/status."""
    if not password:
        return True
    token = _cookie_from_scope(scope, SESSION_COOKIE)
    if token and verify_session_token(password, token):
        return True
    bearer = _bearer_from_scope(scope)
    if bearer is not None and hmac.compare_digest(bearer, password):
        return True
    return False


class DashboardAuthMiddleware:
    """Pure-ASGI so it adds ~zero overhead when auth is off and never
    wraps websocket scopes (those authenticate in the /ws endpoint)."""

    def __init__(self, app: ASGIApp, *, settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        password = getattr(self.settings, "dashboard_password", "") or ""
        if not password:
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path", "")
        if (
            not path.startswith("/api")
            or path == "/api/health"
            or path.startswith("/api/auth/")
            or scope.get("method") == "OPTIONS"
        ):
            await self.app(scope, receive, send)
            return
        if request_is_authenticated(scope, password):
            await self.app(scope, receive, send)
            return
        body = b'{"detail":"authentication required"}'
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
