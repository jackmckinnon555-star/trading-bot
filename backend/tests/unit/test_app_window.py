"""P.77.A — standalone app window (Edge/Chrome ``--app`` mode).

Covers the browser resolution chain (env override → registry → Program
Files probes → Chrome → None), the exact spawn argv (dedicated profile,
first-run-only window size), the dry-run seam, and open_dashboard's
force-browser + fallback semantics. No test ever spawns a real browser:
subprocess.Popen is always monkeypatched (or dry-run short-circuits it).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app import app_window


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """Never inherit window/browser env from the host or other tests."""
    for var in ("TRA_BROWSER", "TRA_FORCE_BROWSER", "TRA_WINDOW_DRY_RUN"):
        monkeypatch.delenv(var, raising=False)


def _fake_browser(tmp_path: Path, name: str = "msedge.exe") -> str:
    exe = tmp_path / name
    exe.write_bytes(b"MZ")
    return str(exe)


# ── find_app_browser ──


def test_tra_browser_override_wins(monkeypatch, tmp_path):
    exe = _fake_browser(tmp_path)
    monkeypatch.setenv("TRA_BROWSER", exe)
    # Registry must never be consulted when the override resolves.
    monkeypatch.setattr(
        app_window, "_registry_app_path",
        lambda *_a: pytest.fail("registry consulted despite TRA_BROWSER"),
    )
    assert app_window.find_app_browser() == exe


def test_tra_browser_missing_falls_through(monkeypatch, tmp_path):
    monkeypatch.setenv("TRA_BROWSER", str(tmp_path / "gone.exe"))
    edge = _fake_browser(tmp_path)
    monkeypatch.setattr(
        app_window, "_registry_app_path",
        lambda exe: edge if exe == "msedge.exe" else None,
    )
    assert app_window.find_app_browser() == edge


def test_edge_registry_preferred_over_chrome(monkeypatch, tmp_path):
    edge = _fake_browser(tmp_path, "msedge.exe")
    chrome = _fake_browser(tmp_path, "chrome.exe")
    monkeypatch.setattr(
        app_window, "_registry_app_path",
        lambda exe: {"msedge.exe": edge, "chrome.exe": chrome}[exe],
    )
    assert app_window.find_app_browser() == edge


def test_program_files_probe_when_registry_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(app_window, "_registry_app_path", lambda *_a: None)
    edge_dir = tmp_path / "Microsoft" / "Edge" / "Application"
    edge_dir.mkdir(parents=True)
    (edge_dir / "msedge.exe").write_bytes(b"MZ")
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "nope"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "nope"))
    assert app_window.find_app_browser() == str(edge_dir / "msedge.exe")


def test_chrome_localappdata_probe_is_last_resort(monkeypatch, tmp_path):
    monkeypatch.setattr(app_window, "_registry_app_path", lambda *_a: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "nope"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "nope"))
    chrome_dir = tmp_path / "Google" / "Chrome" / "Application"
    chrome_dir.mkdir(parents=True)
    (chrome_dir / "chrome.exe").write_bytes(b"MZ")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert app_window.find_app_browser() == str(chrome_dir / "chrome.exe")


def test_no_browser_anywhere_returns_none(monkeypatch, tmp_path):
    monkeypatch.setattr(app_window, "_registry_app_path", lambda *_a: None)
    for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "empty"))
    assert app_window.find_app_browser() is None


# ── open_app_window ──


def _spawn_recorder(monkeypatch):
    calls: list[dict] = []

    def _fake_popen(argv, **kwargs):
        calls.append({"argv": list(argv), **kwargs})

        class _P:  # minimal handle
            pid = 4242

        return _P()

    monkeypatch.setattr(subprocess, "Popen", _fake_popen)
    return calls


def test_open_app_window_argv_shape_first_run(monkeypatch, tmp_path):
    exe = _fake_browser(tmp_path)
    monkeypatch.setenv("TRA_BROWSER", exe)
    monkeypatch.setattr(
        app_window, "_profile_dir",
        lambda: str(tmp_path / "userdata" / "browser-profile"),
    )
    calls = _spawn_recorder(monkeypatch)
    assert app_window.open_app_window("http://127.0.0.1:8765") is True
    assert len(calls) == 1
    argv = calls[0]["argv"]
    assert argv[0] == exe
    assert "--app=http://127.0.0.1:8765" in argv
    profile = str(tmp_path / "userdata" / "browser-profile")
    assert f"--user-data-dir={profile}" in argv
    assert "--no-first-run" in argv
    assert "--no-default-browser-check" in argv
    # first run (profile dir absent) sizes the initial window
    assert "--window-size=1400,900" in argv
    # detached spawn — closing the window never touches the server
    assert calls[0].get("close_fds") is True


def test_open_app_window_no_size_flag_after_first_run(monkeypatch, tmp_path):
    exe = _fake_browser(tmp_path)
    monkeypatch.setenv("TRA_BROWSER", exe)
    profile = tmp_path / "userdata" / "browser-profile"
    profile.mkdir(parents=True)  # profile exists -> geometry is the profile's
    monkeypatch.setattr(app_window, "_profile_dir", lambda: str(profile))
    calls = _spawn_recorder(monkeypatch)
    assert app_window.open_app_window("http://x") is True
    assert "--window-size=1400,900" not in calls[0]["argv"]


def test_dry_run_never_spawns(monkeypatch, tmp_path):
    exe = _fake_browser(tmp_path)
    monkeypatch.setenv("TRA_BROWSER", exe)
    monkeypatch.setenv("TRA_WINDOW_DRY_RUN", "1")
    monkeypatch.setattr(app_window, "_profile_dir", lambda: str(tmp_path / "p"))
    monkeypatch.setattr(
        subprocess, "Popen",
        lambda *a, **k: pytest.fail("dry-run must not spawn"),
    )
    assert app_window.open_app_window("http://x") is True


def test_open_app_window_false_when_no_browser(monkeypatch):
    monkeypatch.setattr(app_window, "find_app_browser", lambda: None)
    assert app_window.open_app_window("http://x") is False


def test_open_app_window_false_on_spawn_failure(monkeypatch, tmp_path):
    exe = _fake_browser(tmp_path)
    monkeypatch.setenv("TRA_BROWSER", exe)
    monkeypatch.setattr(app_window, "_profile_dir", lambda: str(tmp_path / "p"))

    def _boom(*a, **k):
        raise OSError("spawn failed")

    monkeypatch.setattr(subprocess, "Popen", _boom)
    assert app_window.open_app_window("http://x") is False


# ── open_dashboard ──


def test_open_dashboard_force_browser_skips_window(monkeypatch):
    opened = {"url": None}
    monkeypatch.setattr(
        app_window.webbrowser, "open",
        lambda url, **k: opened.__setitem__("url", url) or True,
    )
    monkeypatch.setattr(
        app_window, "open_app_window",
        lambda *_a: pytest.fail("app window must not open under force"),
    )
    app_window.open_dashboard("http://x", force_browser=True)
    assert opened["url"] == "http://x"


def test_open_dashboard_env_force_browser(monkeypatch):
    monkeypatch.setenv("TRA_FORCE_BROWSER", "1")
    opened = {"url": None}
    monkeypatch.setattr(
        app_window.webbrowser, "open",
        lambda url, **k: opened.__setitem__("url", url) or True,
    )
    monkeypatch.setattr(
        app_window, "open_app_window",
        lambda *_a: pytest.fail("app window must not open under env force"),
    )
    app_window.open_dashboard("http://x")
    assert opened["url"] == "http://x"


def test_open_dashboard_prefers_window(monkeypatch):
    monkeypatch.setattr(app_window, "open_app_window", lambda url: True)
    monkeypatch.setattr(
        app_window.webbrowser, "open",
        lambda *a, **k: pytest.fail("browser tab must not open when the "
                                    "window succeeded"),
    )
    app_window.open_dashboard("http://x")


def test_open_dashboard_falls_back_to_browser_tab(monkeypatch):
    """The safety net: no Chromium found (or spawn failed) -> the plain
    default-browser tab, exactly the pre-P.77 behavior. Never a dead end."""
    monkeypatch.setattr(app_window, "open_app_window", lambda url: False)
    opened = {"url": None}
    monkeypatch.setattr(
        app_window.webbrowser, "open",
        lambda url, **k: opened.__setitem__("url", url) or True,
    )
    app_window.open_dashboard("http://x")
    assert opened["url"] == "http://x"


def test_dry_run_is_total_no_browser_tab_fallback(monkeypatch):
    """P.77 review hardening: under TRA_WINDOW_DRY_RUN=1 even the
    browser-tab FALLBACK must not fire (a box with no Chromium would
    otherwise pop a real tab during tests/launch-verify)."""
    monkeypatch.setenv("TRA_WINDOW_DRY_RUN", "1")
    monkeypatch.setattr(app_window, "open_app_window", lambda url: False)
    monkeypatch.setattr(
        app_window.webbrowser, "open",
        lambda *a, **k: pytest.fail("dry-run must never open a browser tab"),
    )
    app_window.open_dashboard("http://x")


def test_versioned_url_appends_the_release(monkeypatch):
    """P.99 — every open asks for the release's page, so a window profile
    that cached an older one can't reuse it."""
    import app._version as version_mod

    monkeypatch.setattr(version_mod, "APP_VERSION", "p50.0")
    assert (
        app_window.versioned_url("http://127.0.0.1:8765")
        == "http://127.0.0.1:8765/?v=p50.0"
    )
    # An earlier stamp is replaced; other parameters survive.
    assert (
        app_window.versioned_url("http://127.0.0.1:8765/?v=p49.9&x=1")
        == "http://127.0.0.1:8765/?x=1&v=p50.0"
    )


def test_versioned_url_leaves_a_dev_checkout_alone(monkeypatch):
    import app._version as version_mod

    monkeypatch.setattr(version_mod, "APP_VERSION", "dev")
    assert app_window.versioned_url("http://127.0.0.1:8765") == "http://127.0.0.1:8765"


def test_open_dashboard_opens_the_versioned_url(monkeypatch):
    import app._version as version_mod

    monkeypatch.setattr(version_mod, "APP_VERSION", "p50.0")
    seen: dict[str, str] = {}
    monkeypatch.setattr(
        app_window, "open_app_window", lambda url: seen.setdefault("url", url) or True
    )
    app_window.open_dashboard("http://127.0.0.1:8765")
    assert seen["url"] == "http://127.0.0.1:8765/?v=p50.0"


def test_open_dashboard_browser_tab_fallback_is_versioned_too(monkeypatch):
    import app._version as version_mod

    monkeypatch.setattr(version_mod, "APP_VERSION", "p50.0")
    monkeypatch.setattr(app_window, "open_app_window", lambda url: False)
    opened = {"url": None}
    monkeypatch.setattr(
        app_window.webbrowser, "open",
        lambda url, **k: opened.__setitem__("url", url) or True,
    )
    app_window.open_dashboard("http://127.0.0.1:8765")
    assert opened["url"] == "http://127.0.0.1:8765/?v=p50.0"


def test_dry_run_is_total_under_force_browser(monkeypatch):
    monkeypatch.setenv("TRA_WINDOW_DRY_RUN", "1")
    monkeypatch.setenv("TRA_FORCE_BROWSER", "1")
    monkeypatch.setattr(
        app_window.webbrowser, "open",
        lambda *a, **k: pytest.fail("dry-run must never open a browser tab"),
    )
    app_window.open_dashboard("http://x")
