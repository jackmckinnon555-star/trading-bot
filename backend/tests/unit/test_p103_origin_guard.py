"""P.103 (G2) — a web page on another site cannot drive the app.

With no dashboard password (the desktop default) every control on
127.0.0.1:8765 is unauthenticated, and a POST with no body and no custom
header is a "simple" cross-origin request: the browser sends it WITHOUT a
CORS preflight. Any web page the operator opened could therefore press KILL,
arm the day or switch the mode (the response is unreadable to the page, but
the side effect happens). A DNS-rebinding page (evil.example resolving to
127.0.0.1) was even same-origin. The origin guard now refuses unsafe /api
requests that a browser marks as coming from another site, from a sandboxed
page (Origin: null), or — with no password set — addressed to a name that
is not loopback or an IP. Requests with no Origin/Referer and no
Sec-Fetch-Site (the installer's WinHttp shutdown POST, scripts, tests) keep
working. The websocket handshake applies the same rule.

Each test fails on the pre-P.103 code unless labelled control. The controls
pin that the app's own window (the exact headers Edge sends from the
127.0.0.1 and localhost origins) is never refused: KILL must never be 403'd.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import ws as ws_api

HOST = "http://127.0.0.1:8765"


def _mk_app(password: str = "", cors=("http://localhost:5173",)) -> FastAPI:
    from app.middleware.origin_guard import OriginGuardMiddleware

    settings = SimpleNamespace(dashboard_password=password, ws_token="",
                               cors_origins=list(cors))
    app = FastAPI()
    app.state.settings = settings
    hits: list[str] = []
    app.state.hits = hits

    @app.post("/api/control/kill")
    async def kill():
        hits.append("kill")
        return {"ok": True}

    @app.get("/api/health")
    async def health():
        return {"status": "OK"}

    @app.post("/not-api")
    async def not_api():
        return {"ok": True}

    app.add_middleware(OriginGuardMiddleware, settings=settings)
    return app


def _post(app, *, base=HOST, headers=None, path="/api/control/kill"):
    with TestClient(app, base_url=base) as c:
        return c.post(path, headers=headers or {})


# ─────────────────────────── refused ───────────────────────────


@pytest.mark.parametrize("origin", [
    "https://evil.example",
    "http://127.0.0.1:9999",           # another local port / app
    "http://localhost:8765.evil.example",
])
def test_a_cross_site_post_is_refused(origin):
    app = _mk_app()
    r = _post(app, headers={"Origin": origin, "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert app.state.hits == []


def test_a_sandboxed_page_origin_null_is_refused():
    app = _mk_app()
    r = _post(app, headers={"Origin": "null"})
    assert r.status_code == 403
    assert app.state.hits == []


def test_a_cross_site_referer_with_no_origin_is_refused():
    app = _mk_app()
    r = _post(app, headers={"Referer": "https://evil.example/page"})
    assert r.status_code == 403


def test_a_browser_cross_site_fetch_with_no_origin_header_is_refused():
    app = _mk_app()
    r = _post(app, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403


def test_dns_rebinding_is_refused_without_a_password():
    """evil.example resolved to 127.0.0.1: the page and the request are
    'same-origin' by name, but the name is not loopback or an IP."""
    app = _mk_app()
    r = _post(app, base="http://evil.example:8765",
              headers={"Origin": "http://evil.example:8765", "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 403
    assert app.state.hits == []


def test_every_unsafe_method_is_guarded():
    from app.middleware.origin_guard import OriginGuardMiddleware

    settings = SimpleNamespace(dashboard_password="", ws_token="", cors_origins=[])
    app = FastAPI()

    @app.api_route("/api/x", methods=["PUT", "PATCH", "DELETE"])
    async def x():
        return {"ok": True}

    app.add_middleware(OriginGuardMiddleware, settings=settings)
    with TestClient(app, base_url=HOST) as c:
        for m in ("PUT", "PATCH", "DELETE"):
            assert c.request(m, "/api/x", headers={"Origin": "https://evil.example"}).status_code == 403


def test_the_real_app_registers_the_guard():
    from app.main import create_app

    app = create_app()
    # No `with`: the lifespan (a full engine boot) is not run; the guard
    # answers before any route or app state is needed.
    r = TestClient(app, base_url=HOST).post(
        "/api/control/kill", headers={"Origin": "https://evil.example"}
    )
    assert r.status_code == 403


# ─────────────────────────── controls: never refused ───────────────────────────


@pytest.mark.parametrize("base,origin", [
    (HOST, HOST),
    ("http://localhost:8765", "http://localhost:8765"),
    ("http://192.168.1.20:8765", "http://192.168.1.20:8765"),
])
def test_control_the_apps_own_window_is_never_refused(base, origin):
    """control — the exact headers Edge sends for a fetch() POST from the
    app window (same-origin, with the referer of the dashboard page)."""
    app = _mk_app()
    r = _post(app, base=base, headers={
        "Origin": origin,
        "Referer": origin + "/?v=p50.2",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
    })
    assert r.status_code == 200
    assert app.state.hits == ["kill"]


def test_control_a_request_with_no_browser_headers_is_allowed():
    """control — the installer's WinHttp shutdown POST, scripts, tests."""
    app = _mk_app()
    assert _post(app).status_code == 200


def test_control_the_dev_server_origin_on_the_allow_list_is_allowed():
    app = _mk_app()
    r = _post(app, headers={"Origin": "http://localhost:5173", "Sec-Fetch-Site": "same-site"})
    assert r.status_code == 200


def test_control_safe_methods_and_non_api_paths_are_untouched():
    app = _mk_app()
    with TestClient(app, base_url=HOST) as c:
        assert c.get("/api/health", headers={"Origin": "https://evil.example"}).status_code == 200
        assert c.post("/not-api", headers={"Origin": "https://evil.example"}).status_code == 200


def test_control_with_a_password_a_named_host_is_left_to_the_login():
    """With a dashboard password (cloud deploy behind a domain) the name is
    not refused by the rebinding rule; same-origin requests pass on."""
    app = _mk_app(password="pw")
    r = _post(app, base="https://tra.example.com",
              headers={"Origin": "https://tra.example.com", "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200


# ─────────────────────────── websocket handshake ───────────────────────────


class _StubBroadcaster:
    async def add_client(self, ws):
        pass

    async def remove_client(self, ws):
        pass

    async def subscribe(self, ws, topics):
        pass

    async def unsubscribe(self, ws, topics=None):
        pass


def _ws_app(cors=()):
    app = FastAPI()
    settings = SimpleNamespace(dashboard_password="", ws_token="", cors_origins=list(cors))
    app.dependency_overrides[ws_api.get_settings] = lambda: settings
    app.dependency_overrides[ws_api.get_broadcaster] = lambda: _StubBroadcaster()
    app.include_router(ws_api.router)
    return app


def _ws_connects(headers, cors=()) -> bool:
    """Starlette's TestClient always sends ``Host: testserver`` on a
    websocket, whatever the base URL."""
    try:
        with TestClient(_ws_app(cors)) as c:
            with c.websocket_connect("/ws", headers=headers) as ws:
                ws.send_json({"type": "PING"})
                ws.receive_text()
                return True
    except Exception:
        return False


def test_a_cross_site_websocket_is_refused():
    assert not _ws_connects({"Origin": "https://evil.example"})


def test_a_rebinding_websocket_is_refused():
    """Same-origin by name (``testserver``), but the name is not loopback
    or an IP and no password is set."""
    assert not _ws_connects({"Origin": "http://testserver"})


def test_control_a_websocket_with_no_origin_or_an_allowed_origin_connects():
    assert _ws_connects({})
    assert _ws_connects({"Origin": "http://localhost:5173"}, cors=("http://localhost:5173",))


# ─────────────────────────── the shared rule, on raw scopes ───────────────────────────


def _scope(kind, host, origin=None, **extra):
    headers = [(b"host", host.encode())]
    if origin is not None:
        headers.append((b"origin", origin.encode()))
    for k, v in extra.items():
        headers.append((k.replace("_", "-").encode(), v.encode()))
    return {"type": kind, "scheme": "http" if kind == "http" else "ws", "headers": headers,
            "method": "POST", "path": "/api/control/kill"}


_S = SimpleNamespace(dashboard_password="", cors_origins=[])


@pytest.mark.parametrize("kind", ["http", "websocket"])
@pytest.mark.parametrize("host,origin", [
    ("127.0.0.1:8765", "http://127.0.0.1:8765"),
    ("localhost:8765", "http://localhost:8765"),
    ("[::1]:8765", "http://[::1]:8765"),
    ("127.0.0.1", "http://127.0.0.1:80"),
])
def test_control_the_apps_own_origin_is_never_refused_on_either_channel(kind, host, origin):
    from app.middleware.origin_guard import refusal_reason

    assert refusal_reason(_scope(kind, host, origin, sec_fetch_site="same-origin"), _S) is None


@pytest.mark.parametrize("kind", ["http", "websocket"])
def test_another_origin_is_refused_on_either_channel(kind):
    from app.middleware.origin_guard import refusal_reason

    assert refusal_reason(_scope(kind, "127.0.0.1:8765", "https://evil.example"), _S)
    assert refusal_reason(_scope(kind, "[::1]:8765", "http://[::1]:9999"), _S)
