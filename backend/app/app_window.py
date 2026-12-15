"""P.77.A — true standalone app window (Edge/Chrome ``--app`` mode).

The operator asked for "a standalone tab on your computer like a true
application". pywebview was rejected (uvicorn owns the main thread, the tray
owns a daemon thread, and it would add a bundled dep + WebView2 bootstrap
risk). Edge is on every Windows 10/11 box, and Chromium's ``--app=URL`` mode
gives exactly the ask with ZERO new dependencies: its own window, its own
taskbar entry (the page favicon), no address bar / tabs.

Key choices:
  - A DEDICATED ``--user-data-dir`` under the app's own data dir
    (``<user_data_dir>/browser-profile``) → the window runs as its own
    browser process with its own taskbar identity, and never touches the
    operator's real Edge/Chrome profile.
  - ``DETACHED_PROCESS`` spawn → closing the window never touches the
    server, and quitting the server never reaps the window.
  - Fallback chain: env override → Edge (registry App Paths, then Program
    Files probes) → Chrome (same trio + LOCALAPPDATA) → the plain default
    browser tab (today's behavior — the safety net, never a dead end).

Env seams (tests + operator escape hatches):
  - ``TRA_BROWSER``          — explicit browser exe path (checked first).
  - ``TRA_FORCE_BROWSER=1``  — always use the default browser tab.
  - ``TRA_WINDOW_DRY_RUN=1`` — log the argv instead of spawning (tests +
    launch-verify can assert the exact command line with no UI side effect).

Stdlib-only (winreg/subprocess/os/webbrowser) + ``app.paths``.
"""
from __future__ import annotations

import os
import subprocess
import sys
import webbrowser

import structlog

log = structlog.get_logger("app_window")

_APP_PATHS_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"


def _registry_app_path(exe_name: str) -> str | None:
    """Resolve a browser exe via the Windows App Paths registry key
    (HKLM first, then HKCU). Returns None off-Windows / not registered."""
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover — win32 always has winreg
        return None
    subkey = rf"{_APP_PATHS_KEY}\{exe_name}"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value, _kind = winreg.QueryValueEx(key, None)
        except OSError:
            continue
        value = (value or "").strip().strip('"')
        if value and os.path.isfile(value):
            return value
    return None


def _edge_probe_paths() -> list[str]:
    out: list[str] = []
    for env in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env)
        if base:
            out.append(
                os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")
            )
    return out


def _chrome_probe_paths() -> list[str]:
    out: list[str] = []
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env)
        if base:
            out.append(
                os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")
            )
    local = os.environ.get("LOCALAPPDATA")
    if local:
        out.append(
            os.path.join(local, "Google", "Chrome", "Application", "chrome.exe")
        )
    return out


def find_app_browser() -> str | None:
    """The Chromium binary the app window will use, or None.

    Order: ``TRA_BROWSER`` env override → Edge via registry App Paths →
    Edge Program Files probes → Chrome via registry → Chrome probes
    (incl. the per-user LOCALAPPDATA install). A set-but-missing override
    logs a warning and falls through to the normal chain (robustness over
    strictness — a stale env var must not kill the window)."""
    override = os.environ.get("TRA_BROWSER")
    if override:
        if os.path.isfile(override):
            return override
        log.warning("app_window.tra_browser_missing", path=override)

    for exe, probes in (
        ("msedge.exe", _edge_probe_paths()),
        ("chrome.exe", _chrome_probe_paths()),
    ):
        found = _registry_app_path(exe)
        if found:
            return found
        for candidate in probes:
            if os.path.isfile(candidate):
                return candidate
    return None


def _profile_dir() -> str:
    from app import paths

    return os.path.join(str(paths.user_data_dir()), "browser-profile")


def open_app_window(url: str) -> bool:
    """Spawn the ``--app`` window. Returns True when a window process was
    launched (or dry-run logged); False when no browser was found or the
    spawn failed — callers then fall back to the default browser tab."""
    browser = find_app_browser()
    if browser is None:
        log.info("app_window.no_chromium_found", note="falling back to browser tab")
        return False

    profile = _profile_dir()
    # Only size the very first window; thereafter the profile remembers the
    # operator's own geometry (the browser creates the dir on first launch).
    first_run = not os.path.isdir(profile)
    argv = [
        browser,
        f"--app={url}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if first_run:
        argv.append("--window-size=1400,900")

    if os.environ.get("TRA_WINDOW_DRY_RUN") == "1":
        log.info("app_window.dry_run", argv=argv)
        return True

    try:
        creationflags = 0
        if sys.platform == "win32":
            creationflags = (
                subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            )
        subprocess.Popen(  # noqa: S603 — argv is our own resolved browser
            argv, creationflags=creationflags, close_fds=True
        )
    except Exception:
        log.warning("app_window.spawn_failed", browser=browser, exc_info=True)
        return False
    log.info("app_window.opened", browser=browser, first_run=first_run)
    return True


def versioned_url(url: str) -> str:
    """P.99 — ``…/?v=<release>`` so every open after an upgrade asks for a
    fresh page instead of reusing one the window profile already holds.

    A source checkout (``APP_VERSION == "dev"``) gets the URL unchanged. Any
    earlier ``v`` is replaced; other query parameters are kept."""
    try:
        from app._version import APP_VERSION
    except Exception:  # noqa: BLE001 — a missing stamp must never block opening
        return url
    version = (APP_VERSION or "").strip()
    if not version or version == "dev":
        return url
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    parts = urlsplit(url)
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k != "v"
    ]
    query.append(("v", version))
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path or "/", urlencode(query), parts.fragment)
    )


def open_dashboard(url: str, *, force_browser: bool = False) -> None:
    """Open the dashboard — the single entry point every surface uses
    (cli boot, second-launch surface, tray "Open Dashboard").

    ``force_browser`` / ``TRA_FORCE_BROWSER=1`` → plain default-browser tab
    (the pre-P.77 behavior, kept as a first-class escape hatch). Otherwise
    the ``--app`` window, falling back to the browser tab when no Chromium
    is found or the spawn fails — never a dead end.

    ``TRA_WINDOW_DRY_RUN=1`` is TOTAL here: neither the window nor the
    browser-tab fallback fires (tests + launch-verify must never pop UI,
    even on a box with no Chromium or with force-browser set).

    P.99 — every surface opens the versioned URL (see `versioned_url`)."""
    url = versioned_url(url)
    dry_run = os.environ.get("TRA_WINDOW_DRY_RUN") == "1"
    if force_browser or os.environ.get("TRA_FORCE_BROWSER") == "1":
        if dry_run:
            log.info("app_window.dry_run_browser_tab", url=url)
            return
        webbrowser.open(url, new=2)
        return
    if not open_app_window(url):
        if dry_run:
            log.info("app_window.dry_run_browser_tab", url=url)
            return
        webbrowser.open(url, new=2)
