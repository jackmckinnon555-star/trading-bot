"""P.103 round 22 — the origin guard after the round-21 review.

security#0: behind a TLS-terminating proxy (the cloud deploy's Caddy) the app
sees ``http`` while the browser's Origin is ``https``: every button on a
named host was refused 403 (the Origin's default port 443 never matched the
Host's default port 80). A Host with no port on a NAMED host now matches an
Origin on the same host at its scheme's default port. IPs and loopback keep
the exact match, and a named host still needs a dashboard password.

security#2: the 403 said only "came from another web site", even for the
DNS-rebinding rule, whose remedy (open the app by IP address, or set a
dashboard password) the operator could not guess. It now names the reason
and the remedy; the kill toast shows it.

security#4: no page could be framed by another site only because nothing
said so: every response now carries X-Frame-Options SAMEORIGIN and
``Content-Security-Policy: frame-ancestors 'self'`` (the Reports drawer
frames same-origin reports, so not 'none').

Each test fails on the round-21 code unless labelled control.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _mk_app(password: str = "pw") -> FastAPI:
    from app.middleware.frame_guard import FrameGuardMiddleware
    from app.middleware.origin_guard import OriginGuardMiddleware

    settings = SimpleNamespace(dashboard_password=password, ws_token="",
                               cors_origins=["http://localhost:5173"])
    app = FastAPI()
    app.state.hits = []

    @app.post("/api/control/kill")
    async def kill():
        app.state.hits.append("kill")
        return {"ok": True}

    @app.get("/api/health")
    async def health():
        return {"status": "OK"}

    @app.get("/")
    async def index():
        return {"page": "spa"}

    app.add_middleware(OriginGuardMiddleware, settings=settings)
    app.add_middleware(FrameGuardMiddleware)
    return app


def _post(app, *, base, headers):
    with TestClient(app, base_url=base) as c:
        return c.post("/api/control/kill", headers=headers)


# ─────────────── security#0: the cloud proxy ───────────────


def test_a_proxied_https_origin_on_the_same_named_host_is_allowed():
    """Caddy terminates TLS and forwards plain http with ``Host:
    trade.example.com``; the browser's Origin is https. Before: 403."""
    app = _mk_app()
    r = _post(app, base="http://trade.example.com",
              headers={"Origin": "https://trade.example.com", "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200
    assert app.state.hits == ["kill"]


@pytest.mark.parametrize("base,origin", [
    # an explicit port in the Host is matched exactly
    ("http://trade.example.com:8000", "https://trade.example.com"),
    # another host name
    ("http://trade.example.com", "https://evil.example"),
    # a non-default port on the Origin
    ("http://trade.example.com", "https://trade.example.com:8443"),
])
def test_control_the_proxy_rule_matches_only_the_same_host_at_a_default_port(base, origin):
    app = _mk_app()
    r = _post(app, base=base, headers={"Origin": origin})
    assert r.status_code == 403
    assert app.state.hits == []


def test_control_ips_and_loopback_keep_the_exact_port_match():
    """The default-port match is for named hosts only: an IP with no port
    in its Host still needs the Origin's port to be the same."""
    from app.middleware.origin_guard import refusal_reason

    s = SimpleNamespace(dashboard_password="", cors_origins=[])
    for host in ("127.0.0.1", "localhost"):
        scope = {"type": "http", "scheme": "http", "method": "POST", "path": "/api/x",
                 "headers": [(b"host", host.encode()), (b"origin", f"https://{host}".encode())]}
        assert refusal_reason(scope, s)


@pytest.mark.parametrize("scheme,origin", [
    # the app itself sees https (a proxy uvicorn trusts, or direct TLS): a
    # plaintext Origin of its own name is another origin
    ("https", "http://trade.example.com"),
    ("wss", "http://trade.example.com"),
    # an https Origin on port 80 is not the proxy pair either
    ("https", "https://trade.example.com:80"),
])
def test_round23_the_proxy_rule_accepts_only_https_origin_against_plain_http(scheme, origin):
    """P.103 round 23 (security#1) — round 22 accepted any same-host Origin
    at 80 or 443 in both directions. Only the TLS-terminating pair passes:
    an https Origin at 443 against an app that sees plain http/ws at 80.
    Each case fails on round 22 (``refusal_reason`` returned None)."""
    from app.middleware.origin_guard import refusal_reason

    s = SimpleNamespace(dashboard_password="pw", cors_origins=[])
    scope = {"type": "http", "scheme": scheme, "method": "POST", "path": "/api/x",
             "headers": [(b"host", b"trade.example.com"), (b"origin", origin.encode())]}
    assert refusal_reason(scope, s) == "cross-site origin"


@pytest.mark.parametrize("scheme", ["http", "ws"])
def test_control_round23_the_tls_proxy_pair_still_passes(scheme):
    """control — the one pair the proxy rule exists for."""
    from app.middleware.origin_guard import refusal_reason

    s = SimpleNamespace(dashboard_password="pw", cors_origins=[])
    scope = {"type": "http", "scheme": scheme, "method": "POST", "path": "/api/x",
             "headers": [(b"host", b"trade.example.com"),
                         (b"origin", b"https://trade.example.com")]}
    assert refusal_reason(scope, s) is None


def test_control_a_proxied_named_host_still_needs_a_dashboard_password():
    app = _mk_app(password="")
    r = _post(app, base="http://trade.example.com",
              headers={"Origin": "https://trade.example.com"})
    assert r.status_code == 403


# ─────────────── security#2: the 403 names the reason and the remedy ───────────────


def test_the_rebinding_refusal_names_the_remedy():
    app = _mk_app(password="")
    r = _post(app, base="http://trade.example.com:8765",
              headers={"Origin": "http://trade.example.com:8765"})
    assert r.status_code == 403
    detail = r.json()["detail"]
    assert "IP address" in detail
    assert "TRA_DASHBOARD_PASSWORD" in detail
    assert r.json()["reason"].startswith("host is not loopback")
    # P.103 round 23 (claims#7) — the password comes first: opening an
    # internet-facing deploy by IP address would leave every control open.
    remedy = detail.split("rebinding).", 1)[1]
    assert remedy.index("TRA_DASHBOARD_PASSWORD") < remedy.index("IP address")
    assert "127.0.0.1" in remedy.split("TRA_DASHBOARD_PASSWORD", 1)[1]


def test_a_cross_site_refusal_says_so_and_carries_its_reason():
    app = _mk_app()
    r = _post(app, base="http://127.0.0.1:8765", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert "another web site" in r.json()["detail"]
    assert r.json()["reason"] == "cross-site origin"


# ─────────────── security#4: framing ───────────────


@pytest.mark.parametrize("path", ["/", "/api/health"])
def test_every_response_forbids_framing_by_another_site(path):
    app = _mk_app()
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        r = c.get(path)
    assert r.headers.get("x-frame-options") == "SAMEORIGIN"
    assert r.headers.get("content-security-policy") == "frame-ancestors 'self'"


def test_the_refusal_forbids_framing_too():
    app = _mk_app()
    r = _post(app, base="http://127.0.0.1:8765", headers={"Origin": "https://evil.example"})
    assert r.headers.get("x-frame-options") == "SAMEORIGIN"


def test_control_a_response_that_sets_its_own_policy_keeps_it():
    from fastapi.responses import PlainTextResponse

    from app.middleware.frame_guard import FrameGuardMiddleware

    app = FastAPI()

    @app.get("/own")
    async def own():
        return PlainTextResponse("x", headers={"X-Frame-Options": "DENY"})

    app.add_middleware(FrameGuardMiddleware)
    with TestClient(app) as c:
        r = c.get("/own")
    assert r.headers.get("x-frame-options") == "DENY"
    assert r.headers.get("content-security-policy") == "frame-ancestors 'self'"


def test_the_real_app_registers_the_frame_guard():
    """P.103 round 23 (tests#4) — round 22 only grepped main.py for the
    class name, which the import line alone supplies. This builds the real
    app (no lifespan: both guards answer before any route or state is
    needed) and checks the headers on a GET and on the origin guard's 403,
    so the frame guard is registered AND outside the origin guard."""
    from app.main import create_app

    c = TestClient(create_app(), base_url="http://127.0.0.1:8765")
    r = c.post("/api/control/kill", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert r.headers.get("x-frame-options") == "SAMEORIGIN"
    assert r.headers.get("content-security-policy") == "frame-ancestors 'self'"
