"""P.55 — headless mode (`--headless` flag / TRA_HEADLESS=1 env) +
log rotation.

Headless skips the browser auto-open AND the system-tray spawn so the
exe can run on a bare VM / under systemd without a display. Docker
bypasses cli.py entirely (uvicorn direct); this path covers everything
else. Log rotation caps the frozen-build file log at 20MB × 5 backups
(it was previously unbounded — a 24/7 instance would fill the disk).
"""
from __future__ import annotations

import logging.handlers

import cli


def test_headless_flag_skips_browser_and_tray(monkeypatch):
    calls = {"browser": 0, "tray": 0}
    monkeypatch.setattr(
        cli, "_open_browser", lambda *a, **k: calls.__setitem__("browser", 1)
    )

    class _FakeServer:
        def __init__(self, config):
            pass

        def run(self, sockets=None):  # P.104 — guard hands over the socket
            return None

    monkeypatch.setattr(cli.uvicorn, "Server", _FakeServer)
    monkeypatch.setattr(
        cli.uvicorn, "Config", lambda *a, **k: object()
    )
    monkeypatch.setattr(cli, "_bootstrap_data", lambda: {})
    monkeypatch.setattr(cli, "_setup_file_logging", lambda: None)
    monkeypatch.setattr(cli, "_cleanup_stale_mei_dirs", lambda: None)

    import app.tray as tray_mod

    monkeypatch.setattr(
        tray_mod,
        "start_tray",
        lambda *a, **k: calls.__setitem__("tray", 1),
    )

    rc = cli.main(["--headless", "--port", "65009"])
    assert rc == 0
    assert calls == {"browser": 0, "tray": 0}


def test_headless_env_var(monkeypatch):
    monkeypatch.setenv("TRA_HEADLESS", "1")
    calls = {"browser": 0, "tray": 0}
    monkeypatch.setattr(
        cli, "_open_browser", lambda *a, **k: calls.__setitem__("browser", 1)
    )

    class _FakeServer:
        def __init__(self, config):
            pass

        def run(self, sockets=None):  # P.104 — guard hands over the socket
            return None

    monkeypatch.setattr(cli.uvicorn, "Server", _FakeServer)
    monkeypatch.setattr(cli.uvicorn, "Config", lambda *a, **k: object())
    monkeypatch.setattr(cli, "_bootstrap_data", lambda: {})
    monkeypatch.setattr(cli, "_setup_file_logging", lambda: None)
    monkeypatch.setattr(cli, "_cleanup_stale_mei_dirs", lambda: None)

    import app.tray as tray_mod

    monkeypatch.setattr(
        tray_mod,
        "start_tray",
        lambda *a, **k: calls.__setitem__("tray", 1),
    )

    rc = cli.main(["--port", "65009"])
    assert rc == 0
    assert calls == {"browser": 0, "tray": 0}


def test_non_headless_still_opens_browser_and_tray(monkeypatch):
    monkeypatch.delenv("TRA_HEADLESS", raising=False)
    calls = {"browser": 0, "tray": 0}
    monkeypatch.setattr(
        cli, "_open_browser", lambda *a, **k: calls.__setitem__("browser", 1)
    )

    class _FakeServer:
        def __init__(self, config):
            pass

        def run(self, sockets=None):  # P.104 — guard hands over the socket
            return None

    monkeypatch.setattr(cli.uvicorn, "Server", _FakeServer)
    monkeypatch.setattr(cli.uvicorn, "Config", lambda *a, **k: object())
    monkeypatch.setattr(cli, "_bootstrap_data", lambda: {})
    monkeypatch.setattr(cli, "_setup_file_logging", lambda: None)
    monkeypatch.setattr(cli, "_cleanup_stale_mei_dirs", lambda: None)

    import app.tray as tray_mod

    monkeypatch.setattr(
        tray_mod,
        "start_tray",
        lambda *a, **k: calls.__setitem__("tray", 1),
    )

    rc = cli.main(["--port", "65010"])
    assert rc == 0
    assert calls == {"browser": 1, "tray": 1}


def test_file_logging_uses_rotating_handler(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "IS_FROZEN", True)

    class _FakePaths:
        @staticmethod
        def user_log_dir():
            return tmp_path

    monkeypatch.setattr(cli, "_paths_for_logging", lambda: _FakePaths)
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        cli._setup_file_logging()
        added = [h for h in root.handlers if h not in before]
        rotating = [
            h
            for h in added
            if isinstance(h, logging.handlers.RotatingFileHandler)
        ]
        assert rotating, "expected a RotatingFileHandler"
        h = rotating[0]
        assert h.maxBytes == 20 * 1024 * 1024
        # P.90 B7: 30 backups (600MB cap) — 5x20MB held ~3.5 days,
        # shorter than the 9-14 day forensic window P.89 needed.
        assert h.backupCount == 30
    finally:
        for h in root.handlers[:]:
            if h not in before:
                root.removeHandler(h)
                h.close()
