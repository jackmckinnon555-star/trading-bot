"""P.103 (G2) — refuse state-changing requests from another web site.

With no dashboard password (the desktop default) every control on
127.0.0.1:8765 is unauthenticated. A POST with no body and no custom header
is a "simple" cross-origin request: a browser sends it WITHOUT a CORS
preflight, so any web page the operator opened could press KILL, arm the
day or switch the mode (CORS only hides the response from that page; the
side effect still happens). A DNS-rebinding page (a name that resolves to
127.0.0.1) was even same-origin by name.

For an unsafe method (POST, PUT, PATCH, DELETE) under /api this middleware
refuses, with 403, a request that a browser marks as:

  * from another origin — its ``Origin`` (or, with no Origin, the origin of
    its ``Referer``) is neither this request's own host nor on the CORS
    allow-list (the Vite dev server);
  * from a sandboxed or opaque page — ``Origin: null``;
  * from another site with neither header — ``Sec-Fetch-Site`` is
    ``cross-site`` or ``same-site``;
  * with no dashboard password set, addressed to a host name that is not
    loopback or an IP literal (DNS rebinding) — browsers send ``Origin`` on
    every POST, so only a browser request can hit this rule.

A request with no Origin, no Referer and no Sec-Fetch-Site (the installer's
WinHttp shutdown POST, scripts, tests) is not a browser request and passes.
Safe methods and non-/api paths pass untouched. The app's own window (Edge
``--app`` on 127.0.0.1 or localhost) is same-origin and always passes.

P.103 round 22 — behind a TLS-terminating proxy (the cloud deploy's Caddy)
the app sees ``http`` while the browser's Origin is ``https``. For a named
host (not loopback, not an IP) whose Host header has no port, an ``https``
Origin on the same host at 443 matches the app's own plain-http address at
80; round 21 compared the default ports too and refused every button.
Round 23 — only that direction: an app that itself sees https does not
accept a plaintext ``http://`` Origin of its own name. The 403 names its
reason, and for the host-name rule the remedy.

The websocket endpoint (api/ws.py) applies the same origin rule to its
handshake: pure-ASGI HTTP middleware never sees websocket scopes.

Registered LAST in main.py so it runs FIRST (outermost).
"""
from __future__ import annotations

import ipaddress
import json
from urllib.parse import urlsplit

import structlog
from starlette.types import ASGIApp, Receive, Scope, Send

log = structlog.get_logger("middleware.origin_guard")

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers") or []:
        if key == name:
            return value.decode("latin-1").strip()
    return None


def _origin_key(url: str) -> tuple[str, int | None] | None:
    """(lower-case host, port) of a URL, the scheme's default port filled
    in; None when it cannot be parsed."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return None
    if not host:
        return None
    if port is None:
        port = _DEFAULT_PORTS.get((parts.scheme or "").lower())
    return host, port


def _host_key(scope: Scope) -> tuple[str, int | None] | None:
    """(lower-case host, port) this request was addressed to, from its Host
    header (the ASGI server address as a fallback)."""
    scheme = str(scope.get("scheme") or "http").lower()
    host = _header(scope, b"host")
    if host:
        return _origin_key(f"{scheme}://{host}")
    server = scope.get("server")
    if server:
        h, p = server[0], server[1]
        return str(h).lower(), p
    return None


def _is_loopback_or_ip(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _host_port_explicit(scope: Scope) -> bool:
    """Whether the Host header names a port. With no Host header the
    server address is used, and that is matched exactly."""
    host = _header(scope, b"host")
    if not host:
        return True
    try:
        return urlsplit(f"http://{host}").port is not None
    except ValueError:
        return True


def _proxied_default_port(scope: Scope, origin: str, key, own) -> bool:
    """P.103 round 22 (security#0) — the same named host behind a
    TLS-terminating proxy. The proxy forwards plain http with a Host that
    has no port, so the app's own address reads (host, 80) while the
    browser's https Origin reads (host, 443). Only for a named host whose
    Host header names no port; an IP or loopback address keeps the exact
    match, and a named host still needs a dashboard password (the rule after
    this one).

    P.103 round 23 (security#1) — only that direction. Round 22 accepted
    any same-host Origin at 80 or 443, so an app that itself sees https (a
    proxy uvicorn trusts, or direct TLS) accepted a plaintext http:// Origin
    of its own name, and odd forms such as https://host:80."""
    try:
        origin_scheme = (urlsplit(origin).scheme or "").lower()
    except ValueError:
        return False
    return (
        origin_scheme == "https"
        and key == (own[0], 443)
        and own[1] == 80
        and str(scope.get("scheme") or "http").lower() in ("http", "ws")
        and not _is_loopback_or_ip(own[0])
        and not _host_port_explicit(scope)
    )


def refusal_detail(reason: str) -> str:
    """P.103 round 22 (security#2) — what the 403 tells the operator (the
    kill toast shows it). Round 21 said "came from another web site" for
    every rule, including the host-name rule, whose remedy it hid."""
    if reason.startswith("host is not loopback"):
        return (
            "refused: with no dashboard password this app only accepts browser "
            "requests addressed to 127.0.0.1, localhost or an IP address (a "
            "guard against DNS rebinding). Set TRA_DASHBOARD_PASSWORD (required "
            "for an app reachable from the internet), or on this computer open "
            "it at 127.0.0.1 (on your own network, by its IP address)."
        )
    return (
        f"refused: this request came from another web site ({reason}). Use "
        "the app's own window or address."
    )


def refusal_reason(scope: Scope, settings) -> str | None:
    """Why a browser-marked request from another site is refused, else None.

    Shared by the HTTP middleware (unsafe /api methods) and the websocket
    handshake. Never raises: an unparseable header is refused only when it
    is a browser's (Origin/Referer present), never guessed at otherwise."""
    origin = _header(scope, b"origin")
    source = "origin"
    if not origin:
        referer = _header(scope, b"referer")
        if referer:
            origin, source = referer, "referer"
    if not origin:
        site = (_header(scope, b"sec-fetch-site") or "").lower()
        if site in ("cross-site", "same-site"):
            return f"sec-fetch-site {site} with no origin"
        return None
    if origin.lower() == "null":
        return "origin null (a sandboxed or opaque page)"
    allowed = {
        k for k in (
            _origin_key(str(o)) for o in (getattr(settings, "cors_origins", None) or [])
        ) if k is not None
    }
    key = _origin_key(origin)
    if key is None:
        return f"unparseable {source}"
    if key in allowed:
        return None
    own = _host_key(scope)
    if own is None or (key != own and not _proxied_default_port(scope, origin, key, own)):
        return f"cross-site {source}"
    password = getattr(settings, "dashboard_password", "") or ""
    if not password and not _is_loopback_or_ip(own[0]):
        return "host is not loopback or an IP and no dashboard password is set"
    return None


class OriginGuardMiddleware:
    """Pure ASGI; websocket and lifespan scopes pass through untouched."""

    def __init__(self, app: ASGIApp, *, settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or str(scope.get("method") or "").upper() not in UNSAFE_METHODS
            or not str(scope.get("path") or "").startswith("/api")
        ):
            await self.app(scope, receive, send)
            return
        reason = refusal_reason(scope, self.settings)
        if reason is None:
            await self.app(scope, receive, send)
            return
        log.warning(
            "origin_guard.refused",
            method=scope.get("method"),
            path=scope.get("path"),
            origin=_header(scope, b"origin"),
            reason=reason,
        )
        body = json.dumps(
            {"detail": refusal_detail(reason), "reason": reason}
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
