"""P.76.G — single-instance guard surfaces the running instance.

The Startup-folder shortcut and the keep-alive Task Scheduler job both
launch `--no-browser`, so they silently own port 8765 with no window.
Before P.76.G, when the operator double-clicked the app icon (a
FOREGROUND, browser-ful launch) the single-instance guard just exited —
so the app appeared to "do nothing." Now a foreground launch that finds
8765 already bound opens the browser to the running instance instead,
while a background `--no-browser` relaunch still exits quietly (its
design requires that).
"""
from __future__ import annotations

import http.server
import socketserver
import threading

import cli


def _common_mocks(monkeypatch):
    monkeypatch.setattr(cli, "_bootstrap_data", lambda: {})
    monkeypatch.setattr(cli, "_setup_file_logging", lambda: None)
    monkeypatch.setattr(cli, "_cleanup_stale_mei_dirs", lambda: None)

    class _FakeServer:
        def __init__(self, config):
            pass

        # P.104 — uvicorn is now handed the socket the guard already bound,
        # so run() takes `sockets`.
        def run(self, sockets=None):
            _FakeServer.ran = True
            _FakeServer.sockets = sockets

    _FakeServer.ran = False
    _FakeServer.sockets = None
    monkeypatch.setattr(cli.uvicorn, "Server", _FakeServer)
    monkeypatch.setattr(cli.uvicorn, "Config", lambda *a, **k: object())
    return _FakeServer


def test_foreground_launch_surfaces_running_instance(monkeypatch):
    """Operator double-clicks the icon (no --no-browser) while an instance
    already owns 8765 → open the browser to it, start NO duplicate engine."""
    monkeypatch.delenv("TRA_HEADLESS", raising=False)
    server = _common_mocks(monkeypatch)
    # Simulate 8765 already bound: the guard fails to acquire the port.
    monkeypatch.setattr(
        cli, "_acquire_port", lambda preferred=8765, host="127.0.0.1": (0, None)
    )

    surfaced = {"called": 0, "host": None, "port": None}

    def _fake_surface(host="127.0.0.1", *, port=8765, **k):
        surfaced["called"] += 1
        surfaced["host"] = host
        surfaced["port"] = port
        return True

    monkeypatch.setattr(cli, "_open_running_instance", _fake_surface)

    rc = cli.main([])
    assert rc == 0
    assert surfaced["called"] == 1
    assert surfaced["port"] == 8765
    assert server.ran is False  # no duplicate engine started


def test_background_no_browser_relaunch_stays_silent(monkeypatch):
    """Keep-alive / Startup relaunch (--no-browser) that finds 8765 bound
    must exit quietly without surfacing a browser."""
    monkeypatch.delenv("TRA_HEADLESS", raising=False)
    server = _common_mocks(monkeypatch)
    monkeypatch.setattr(
        cli, "_acquire_port", lambda preferred=8765, host="127.0.0.1": (0, None)
    )

    surfaced = {"called": 0}
    monkeypatch.setattr(
        cli,
        "_open_running_instance",
        lambda *a, **k: surfaced.__setitem__("called", surfaced["called"] + 1),
    )

    rc = cli.main(["--no-browser"])
    assert rc == 0
    assert surfaced["called"] == 0
    assert server.ran is False


def test_headless_relaunch_stays_silent(monkeypatch):
    """Headless launch that finds 8765 bound also exits without a browser."""
    monkeypatch.setenv("TRA_HEADLESS", "1")
    _common_mocks(monkeypatch)
    monkeypatch.setattr(
        cli, "_acquire_port", lambda preferred=8765, host="127.0.0.1": (0, None)
    )
    surfaced = {"called": 0}
    monkeypatch.setattr(
        cli,
        "_open_running_instance",
        lambda *a, **k: surfaced.__setitem__("called", surfaced["called"] + 1),
    )
    rc = cli.main([])
    assert rc == 0
    assert surfaced["called"] == 0


class _HealthHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/api/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *a):  # silence
        pass


def test_open_running_instance_opens_when_health_ok(monkeypatch):
    srv = socketserver.TCPServer(("127.0.0.1", 0), _HealthHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    opened = {"url": None}
    try:
        # P.77.A — force the plain-browser path so the test exercises the
        # patched webbrowser.open instead of spawning a real Edge window.
        monkeypatch.setenv("TRA_FORCE_BROWSER", "1")
        monkeypatch.setattr(
            cli.webbrowser,
            "open",
            lambda url, **k: opened.__setitem__("url", url) or True,
        )
        ok = cli._open_running_instance("127.0.0.1", port=port, probe_timeout_s=3.0)
        assert ok is True
        assert opened["url"] == f"http://127.0.0.1:{port}"
    finally:
        srv.shutdown()
        srv.server_close()


def test_open_running_instance_no_browser_when_unreachable(monkeypatch):
    """A bound-but-not-ours port (health never answers) must NOT open a
    browser to an unidentified local service."""
    # Reserve an ephemeral port, then close it so nothing listens there.
    with socketserver.TCPServer(("127.0.0.1", 0), _HealthHandler) as tmp:
        dead_port = tmp.server_address[1]
    opened = {"n": 0}
    monkeypatch.setenv("TRA_FORCE_BROWSER", "1")  # P.77.A — no app window
    monkeypatch.setattr(
        cli.webbrowser,
        "open",
        lambda *a, **k: opened.__setitem__("n", opened["n"] + 1),
    )
    ok = cli._open_running_instance("127.0.0.1", port=dead_port, probe_timeout_s=0.8)
    assert ok is False
    assert opened["n"] == 0
