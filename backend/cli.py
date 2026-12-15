"""TRA Trading — desktop launcher.

Entry point for the PyInstaller-packaged single binary. Responsibilities:

  1. Resolve the per-user data directory (creates if missing).
  2. Bootstrap the SQLite schema (idempotent).
  3. Bind port 8765. Single-instance: a DEFAULT launch (no explicit
     --port) that finds 8765 already bound does NOT start a duplicate —
     it opens a window to the running instance (foreground) or exits
     quietly (background --no-browser). Pass --port to run a second
     instance deliberately (e.g. a scratch-port launch-verify).
  4. Start the FastAPI server in-process (windowed — no console).
  5. Open the dashboard as a standalone app window (Edge/Chrome --app
     mode, P.77.A; falls back to a default-browser tab when no Chromium
     browser is found).
  6. Spawn the system-tray icon; quitting is via the tray's Quit item or
     the dashboard's Settings → Quit TRA Trading (both flip the same
     shutdown lever — app.shutdown, P.78.A2). Closing the app window
     never stops the server.

Usage:
  TraTrading.exe                 # default: open the app window
  TraTrading.exe --browser       # open a plain browser tab instead
  TraTrading.exe --no-browser    # open no window (Startup/keep-alive)
  TraTrading.exe --headless      # no window AND no tray (cloud/CI)
  TraTrading.exe --port 9000     # explicit port
  TraTrading.exe --host 0.0.0.0  # expose to LAN (advanced)
"""
from __future__ import annotations
import argparse
import io
import logging
import os
import socket
import sys
import threading
import time
import webbrowser
from contextlib import closing
from pathlib import Path


# Force UTF-8 on stdout/stderr BEFORE importing structlog/uvicorn so the
# Windows default cp1252 console doesn't blow up logging the first time
# we emit a non-ASCII character (arrows, ellipsis, redacted bullets).
def _force_utf8_streams() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            try:
                buf = getattr(stream, "buffer", None)
                if buf is not None:
                    setattr(
                        sys,
                        stream_name,
                        io.TextIOWrapper(buf, encoding="utf-8", errors="replace"),
                    )
            except Exception:
                pass

# P.41.N — windowed-build std-stream guard.
#
# When PyInstaller packages us with `console=False` (P.41.M), there is
# no console attached, so Python sets `sys.stdout`, `sys.stderr`, and
# `sys.stdin` to None. Any later `print()`, `logging.basicConfig(
# stream=sys.stdout)`, or `input()` then crashes the process before
# the server can boot — which is exactly the bug p41.4.5 shipped with.
#
# Rebind every missing stream to an os.devnull-backed file object so
# all of those call sites become harmless no-ops. Real diagnostics are
# unaffected: cli.py:_setup_file_logging() adds a FileHandler that
# writes to user_log_dir()/tra-trading.log independent of these
# streams, so nothing important is lost — only the cosmetic startup
# banner is discarded.
def _ensure_std_streams() -> None:
    specs = (("stdout", "w"), ("stderr", "w"), ("stdin", "r"))
    for stream_name, mode in specs:
        if getattr(sys, stream_name, None) is not None:
            continue
        try:
            sink = open(os.devnull, mode, encoding="utf-8", errors="replace")
            setattr(sys, stream_name, sink)
        except Exception:
            # If even devnull can't be opened, leave the stream None;
            # downstream callers must still guard. Best-effort only.
            pass


_force_utf8_streams()
_ensure_std_streams()
# Belt + braces — Python 3.12 honours these for child loggers/encoders.
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONUTF8", "1")


import structlog
import uvicorn


# When PyInstaller bundles us, sys.frozen is set. Use this to hide noisy
# stderr from a packaged double-click.
IS_FROZEN = bool(getattr(sys, "frozen", False))


def _frozen_security_defaults() -> None:
    """P.103 round 22 — the installed app trusts no dev-server origin by
    default. CORS_ORIGINS defaults to the Vite dev server (localhost:5173) for
    development. The installed app has no dev server, and on the operator's
    machine that port belongs to another app, whose pages could then send
    requests to this app's controls (and read the answers). A CORS_ORIGINS
    environment variable is kept; a source run keeps the dev default.
    P.103 round 23 (claims#6) — a CORS_ORIGINS in a .env file is not: the
    default set here is an environment variable, which outranks .env."""
    if IS_FROZEN:
        os.environ.setdefault("CORS_ORIGINS", "[]")


def _cleanup_stale_mei_dirs() -> None:
    r"""P.31 F15 — Best-effort cleanup of stale PyInstaller extraction dirs.

    With `runtime_tmpdir=None` PyInstaller extracts the ~120MB bundle
    to `%TEMP%\_MEI<PID>` per launch. Graceful exit cleans up; crashes
    leak the dir. Repeated dev cycles or actual crashes accumulate
    multi-GB of stale folders.

    P.54 — rename-probe before deleting. Windows only locks files with
    OPEN handles (the exe image, loaded DLLs) — plain data files inside
    a RUNNING instance's _MEI dir (the certifi CA bundle, the bundled
    key JSON, web_static) delete just fine, so the old
    `rmtree(ignore_errors=True)` could gut a live second instance
    (observed during the p41.7.8 launch-verify: the running app lost
    its CA bundle and every HTTPS call started failing). Renaming a
    directory, however, fails whenever ANY handle is open anywhere
    inside it — a successful rename proves the dir is truly stale.
    """
    if not IS_FROZEN:
        return
    try:
        import glob
        import shutil
        import tempfile
        # Skip our own extraction dir (current process is using it).
        my_meipass = getattr(sys, "_MEIPASS", None)
        for stale in glob.glob(os.path.join(tempfile.gettempdir(), "_MEI*")):
            if my_meipass and os.path.normpath(stale) == os.path.normpath(my_meipass):
                continue
            probe = stale + ".stale-sweep"
            try:
                os.rename(stale, probe)
            except OSError:
                # Rename refused → something inside is in use: another
                # live TraTrading instance owns it. Leave it alone.
                continue
            shutil.rmtree(probe, ignore_errors=True)
    except Exception:
        # Cleanup failure must never block the launch.
        pass


def _acquire_port(
    preferred: int = 8765, host: str = "127.0.0.1"
) -> tuple[int, socket.socket | None]:
    """Bind and HOLD `preferred` on `host`, returning (port, listener).

    P.104 — the old `_find_free_port` bound a probe socket and closed it
    again, returning only the number. But uvicorn with `lifespan="on"`
    does not bind until the ENTIRE lifespan startup has run (~14 s on this
    app), so for that whole window port 8765 was still free: a second
    launch sailed through the single-instance guard, booted a complete
    duplicate trading engine, read the live instance's
    `clean_shutdown={"clean": False}` row and reported it as CRASHED.
    That is what produced the 2026-09-22 20:55 `PROCESS_RESTART_UNEXPECTED`
    with `outage_s: 1` while the first instance was demonstrably alive.

    Holding the socket closes the window: the port is owned from the
    instant the guard passes, and the same socket is handed to uvicorn so
    it never re-binds.

    On Windows `SO_REUSEADDR` lets a second process bind an address another
    socket already holds — which would defeat the guard outright — so the
    listener deliberately does NOT set it there. POSIX keeps it so a
    restart after TIME_WAIT is not blocked.

    `host` must be the SAME address uvicorn would have bound, because this
    socket becomes the real listener — binding loopback here while the
    caller asked for 0.0.0.0 would silently narrow the app's reachability.

    Returns `(preferred, sock)` when the port was acquired, or
    `(0, None)` when another instance already owns it.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name != "nt":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, preferred))
        sock.listen(128)
    except OSError:
        sock.close()
        return 0, None
    return preferred, sock


def _paths_for_logging():
    """Indirection so tests can point the log dir at a tmp path."""
    from app import paths

    return paths


def _setup_file_logging() -> None:
    """When packaged, mirror logs to <user_log_dir>/tra-trading.log so
    operators can inspect crashes without a terminal.

    P.55 — RotatingFileHandler. The old plain FileHandler grew
    unbounded; a 24/7 instance (cloud / always-on desktop) would
    eventually fill the disk. P.90 B7 — backupCount 5 → 30 (600MB cap):
    5×20MB held only ~3.5 days of history, SHORTER than the 9–14 day
    window the P.89 phantom-close forensics actually needed."""
    if not IS_FROZEN:
        return
    try:
        import logging.handlers

        paths = _paths_for_logging()
        log_path = paths.user_log_dir() / "tra-trading.log"
        handler = logging.handlers.RotatingFileHandler(
            log_path,
            maxBytes=20 * 1024 * 1024,
            backupCount=30,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s — %(message)s")
        )
        logging.getLogger().addHandler(handler)
        logging.getLogger().setLevel(logging.INFO)
        # P.100 verification V18 — httpx's INFO request line carries the full
        # URL, and the ntfy topic (a secret) is in that URL. In the frozen
        # build basicConfig is a no-op, so quiet them here too.
        for _name in ("httpx", "httpcore"):
            logging.getLogger(_name).setLevel(logging.WARNING)
    except Exception:
        pass


def _bootstrap_data() -> dict:
    """Create the user-data dir + run programmatic alembic.

    Returns a small status dict for logging.
    """
    from app import paths
    from app.config import Settings
    from app.db.bootstrap import bootstrap_database_sync

    user_dir = paths.user_data_dir()
    settings = Settings()
    db_url = settings.database_url
    result = bootstrap_database_sync(db_url)
    return {
        "user_data_dir": str(user_dir),
        "database_url": db_url,
        **result,
    }


def _open_browser(
    url: str,
    *,
    host: str = "127.0.0.1",
    port: int,
    poll_timeout_s: float = 30.0,
    force_browser: bool = False,
) -> None:
    """Wait for uvicorn to bind, then open the dashboard.

    P.31 F2 — On a fresh PyInstaller cold-extract uvicorn can take
    5-12s to bind. The previous fixed `time.sleep(1.0)` raced against
    that and the browser hit an unbound port → "site can't be reached"
    flash. This polls the local port at 200ms intervals; once the bind
    succeeds, opens the URL. Hard fallback at the timeout to avoid
    leaving the operator without a window.

    P.77.A — opens a standalone app WINDOW (Edge/Chrome `--app` mode:
    own window, own taskbar entry) via `app.app_window.open_dashboard`,
    which itself falls back to the default browser tab when no Chromium
    is found or `--browser`/`TRA_FORCE_BROWSER=1` asks for the old
    behavior.
    """
    def _go():
        deadline = time.monotonic() + poll_timeout_s
        while time.monotonic() < deadline:
            with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as s:
                s.settimeout(0.25)
                try:
                    s.connect((host, port))
                    break
                except (OSError, socket.timeout):
                    time.sleep(0.20)
        # Best-effort open. If we hit the timeout, open anyway — the
        # window will show its own connection-refused page and the
        # operator can refresh.
        try:
            from app.app_window import open_dashboard

            open_dashboard(url, force_browser=force_browser)
        except Exception:
            webbrowser.open(url, new=2)
    threading.Thread(target=_go, daemon=True).start()


def _open_running_instance(
    host: str = "127.0.0.1",
    *,
    port: int = 8765,
    probe_timeout_s: float = 6.0,
    force_browser: bool = False,
) -> bool:
    """P.76.G — a foreground launch found port 8765 already bound.

    An instance is already running (typically the Startup-folder shortcut
    or the keep-alive Task Scheduler job — both launch `--no-browser`, so
    they own the port silently with no window). Before P.76.G the
    single-instance guard just exited, so double-clicking the app icon
    appeared to do nothing. Instead: confirm the running instance really is
    TRA Trading (via `/api/health`, which is auth-exempt) and open the
    operator's browser to it. Synchronous (the caller returns immediately
    after, so a daemon thread would be killed before it fired).

    Returns True iff the browser was opened. When the bound port never
    answers `/api/health` (a foreign service, or a wedged instance) we do
    NOT open a browser to an unidentified local service — we log and let
    the caller exit.
    """
    import urllib.request

    log = structlog.get_logger("cli")
    url = f"http://{host}:{port}"
    health = f"{url}/api/health"
    deadline = time.monotonic() + probe_timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health, timeout=1.0) as resp:
                if getattr(resp, "status", None) == 200 or resp.getcode() == 200:
                    log.info("cli.opening_running_instance", url=url)
                    # P.77.A — a second foreground launch surfaces the running
                    # instance as a standalone app WINDOW (no IPC needed; the
                    # window is just a fresh `--app` process at the same URL).
                    try:
                        from app.app_window import open_dashboard

                        open_dashboard(url, force_browser=force_browser)
                    except Exception:
                        webbrowser.open(url, new=2)
                    return True
        except Exception:
            time.sleep(0.3)
    log.warning(
        "cli.running_instance_unconfirmed",
        url=url,
        note=(
            "port is bound but /api/health did not respond — not opening a "
            "browser to an unidentified local service"
        ),
    )
    return False


def _confirm_destructive(summary: str) -> bool:
    """P.41.N — confirm a destructive wipe.

    On an interactive console, read a y/N answer from stdin. In a
    windowed build there is no console (stdin is the devnull sink), so
    `input()` would raise EOFError — instead pop a native Windows
    Yes/No dialog. If neither path is available, return False so the
    reset aborts: we NEVER wipe without explicit consent.
    """
    stdin = getattr(sys, "stdin", None)
    is_tty = False
    try:
        is_tty = bool(stdin is not None and stdin.isatty())
    except Exception:
        is_tty = False

    if is_tty:
        try:
            return input("  Continue? [y/N]: ").strip().lower() == "y"
        except (EOFError, OSError):
            return False

    # No real console — windowed build. Use a native confirm dialog.
    if sys.platform == "win32":
        try:
            import ctypes

            MB_YESNO = 0x4
            MB_ICONWARNING = 0x30
            IDYES = 6
            rc = ctypes.windll.user32.MessageBoxW(  # type: ignore[attr-defined]
                0,
                summary + "\n\nContinue? This cannot be undone.",
                "TRA Trading — Reset",
                MB_YESNO | MB_ICONWARNING,
            )
            return rc == IDYES
        except Exception:
            return False
    # Non-Windows windowed/piped invocation — fail safe.
    return False


_AUTOSTART_TASK_NAME = "TRA Trading Keep-Alive"


def _autostart_target_exe() -> str:
    """Path to relaunch. In a frozen build it's the packaged exe; in a
    dev checkout it's `python -m cli` via the current interpreter."""
    if IS_FROZEN:
        return sys.executable  # the TraTrading.exe itself
    # Dev fallback — best-effort; autostart is really a packaged feature.
    return sys.executable


def _install_autostart() -> int:
    """P.48 — register a Windows Task Scheduler keep-alive job.

    The job triggers at logon AND every 2 hours, and relaunches the
    TRA Trading exe. Because the app binds a fixed local port and a
    second instance exits fast when the port is taken, the 2h repeat
    is effectively a cheap "is it still running? if not, start it"
    keep-alive without needing a separate watchdog process.

    Idempotent: re-running replaces the existing task (`/F`). Windows
    only — on any other OS (or any failure) it logs + returns non-zero
    rather than raising.
    """
    if sys.platform != "win32":
        print("  --install-autostart is Windows-only; skipped.")
        return 1
    exe = _autostart_target_exe()
    # schtasks builds the job. /SC ONLOGON installs the logon trigger;
    # a second /SC MINUTE pass adds the 2h repeat (schtasks can't do
    # both triggers in one call, so we register, then modify).
    import subprocess
    try:
        # Primary registration: run at logon, highest privileges,
        # launch the exe with --no-browser (keep-alive shouldn't pop a
        # browser tab every relaunch).
        cmd = [
            "schtasks", "/Create", "/F",
            "/TN", _AUTOSTART_TASK_NAME,
            "/TR", f'"{exe}" --no-browser',
            "/SC", "ONLOGON",
            "/RL", "LIMITED",
        ]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"  autostart registration failed: {r.stderr.strip()}")
            return 1
        # Add a 2-hour repeat as a second scheduled trigger so a
        # crashed/closed app self-heals during the day.
        cmd2 = [
            "schtasks", "/Create", "/F",
            "/TN", _AUTOSTART_TASK_NAME + " (2h)",
            "/TR", f'"{exe}" --no-browser',
            "/SC", "HOURLY", "/MO", "2",
            "/RL", "LIMITED",
        ]
        r2 = subprocess.run(cmd2, capture_output=True, text=True)
        if r2.returncode != 0:
            # The logon trigger is the important one; the repeat is a
            # bonus. Don't fail the whole install if only the repeat
            # couldn't register.
            print(f"  note: 2h keep-alive repeat not registered: "
                  f"{r2.stderr.strip()}")
        print(f"  registered Windows Task Scheduler job "
              f"'{_AUTOSTART_TASK_NAME}' → {exe}")
        return 0
    except Exception as e:
        print(f"  autostart registration error: {e}")
        return 1


def _uninstall_autostart() -> int:
    """Remove the keep-alive Task Scheduler jobs. Idempotent."""
    if sys.platform != "win32":
        print("  --uninstall-autostart is Windows-only; skipped.")
        return 1
    import subprocess
    removed = 0
    for tn in (_AUTOSTART_TASK_NAME, _AUTOSTART_TASK_NAME + " (2h)"):
        try:
            r = subprocess.run(
                ["schtasks", "/Delete", "/F", "/TN", tn],
                capture_output=True, text=True,
            )
            if r.returncode == 0:
                removed += 1
        except Exception:
            pass
    print(f"  removed {removed} keep-alive task(s).")
    return 0


def _do_reset() -> int:
    """Wipe user-data dir + clear all keychain credentials. Interactive.

    Used before sharing the binary or before a fresh trial. Refuses to
    proceed unless the operator confirms.
    """
    try:
        from app import paths
        from app.modules import secrets as secrets_mod
    except Exception as e:  # pragma: no cover — import path issues only
        print(f"reset failed: {e}")
        return 1

    user_dir = paths.user_data_dir()
    print()
    print("  TRA Trading - Reset")
    print(f"  This will:")
    print(f"    * delete  {user_dir}")
    print(f"    * clear   {len(secrets_mod.CRED_NAMES)} keychain entries "
          f"under {secrets_mod.SERVICE_ID}")
    print()
    summary = (
        f"This will delete {user_dir} and clear "
        f"{len(secrets_mod.CRED_NAMES)} keychain entries."
    )
    if not _confirm_destructive(summary):
        print("  Aborted.")
        return 1

    # 1. Wipe user-data dir.
    try:
        import shutil
        if user_dir.exists():
            shutil.rmtree(user_dir, ignore_errors=False)
            print(f"  removed {user_dir}")
    except Exception as e:
        print(f"  warn: could not remove {user_dir}: {e}")
        # P.77.A — the standalone app window keeps a Chromium profile at
        # <user_dir>/browser-profile; while a window is open those files
        # are locked and the wipe stops partway. Name the fix.
        print(
            "  hint: close any open TRA Trading window (and Edge/Chrome "
            "processes using the browser-profile folder), then re-run "
            "--reset."
        )

    # 2. Clear keychain entries (best-effort per name).
    # P.91 — this used to call a non-existent `secrets.delete` (swallowed
    # AttributeError → "cleared 0/12" every time, keys never removed).
    # `delete_all` is the real wipe and covers retired names too.
    all_names = tuple(secrets_mod.CRED_NAMES) + tuple(
        getattr(secrets_mod, "CRED_NAMES_RETIRED", ())
    )
    try:
        cleared = secrets_mod.delete_all("default")
    except Exception as e:
        cleared = 0
        print(f"  warn: keychain wipe failed: {e}")
    print(f"  cleared {cleared}/{len(all_names)} keychain entries")
    print()
    print("  Reset complete. Re-launch TraTrading.exe for a fresh start.")
    return 0


def main(argv: list[str] | None = None) -> int:
    _frozen_security_defaults()
    parser = argparse.ArgumentParser(
        prog="tra-trading",
        description="TRA Trading desktop — algorithmic trading platform",
    )
    parser.add_argument("--host", default="127.0.0.1",
                        help="bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=0,
                        help="bind port (default: auto-select)")
    parser.add_argument("--no-browser", action="store_true",
                        help="open no app window or browser tab at startup "
                             "(the Startup shortcut / keep-alive task use "
                             "this; the tray icon still runs)")
    parser.add_argument("--browser", action="store_true",
                        help="P.77 — open the dashboard in a plain default-"
                             "browser TAB instead of the standalone app "
                             "window (also TRA_FORCE_BROWSER=1)")
    parser.add_argument("--headless", action="store_true",
                        help="P.55 — no browser auto-open AND no system "
                             "tray (for bare-VM / systemd / service "
                             "runs). Also enabled by TRA_HEADLESS=1.")
    parser.add_argument("--log-level", default="info",
                        choices=["debug", "info", "warning", "error"])
    parser.add_argument("--demo", action="store_true",
                        help="boot in DEMO mode (virtual fills; no real "
                             "broker required — for screenshots / Loom / "
                             "first-run trial)")
    parser.add_argument("--reset", action="store_true",
                        help="WIPE the user-data dir + clear keychain "
                             "credentials, then exit. Asks for y/n confirm. "
                             "Useful before sharing the binary or starting "
                             "a clean trial.")
    parser.add_argument("--install-autostart", action="store_true",
                        help="P.48 — register a Windows Task Scheduler "
                             "keep-alive job (logon trigger + 2h repeat) "
                             "that relaunches TRA Trading if it isn't "
                             "already running, then exit. Idempotent.")
    parser.add_argument("--uninstall-autostart", action="store_true",
                        help="Remove the Windows Task Scheduler keep-alive "
                             "job registered by --install-autostart, then "
                             "exit.")
    args = parser.parse_args(argv)

    # --reset short-circuits everything else.
    if args.reset:
        return _do_reset()

    # P.48 — autostart registration short-circuits too (no server boot).
    if getattr(args, "install_autostart", False):
        return _install_autostart()
    if getattr(args, "uninstall_autostart", False):
        return _uninstall_autostart()

    # --demo: pin MODE for this process before lifespan reads Settings().
    if args.demo:
        os.environ["MODE"] = "DEMO"

    _setup_file_logging()
    # P.31 F15 — sweep stale `%TEMP%\_MEI*` from prior crashes before
    # we add our own. Best-effort; never blocks startup.
    _cleanup_stale_mei_dirs()
    log = structlog.get_logger("cli")

    # 1. Pick port. P.72 — single-instance guard. A DEFAULT (auto-select)
    # launch must NOT silently fall back to a random free port when 8765 is
    # already bound: that starts a FULL duplicate trading engine (SQLite WAL
    # permits concurrent multi-process opens, so the DB layer won't stop it),
    # and the --install-autostart keep-alive job's "relaunch if not running"
    # design explicitly depends on a second instance exiting fast when the
    # port is owned. So: if no explicit --port was given and 8765 is taken,
    # exit cleanly instead of duplicating the engine. An explicit --port
    # (operator override / launch-verify scratch port) is honored verbatim.
    # P.55 — headless: no browser, no tray (cloud VM / service runs).
    # Computed before the port guard so the guard can decide whether to
    # surface an already-running instance in the browser.
    headless = bool(
        getattr(args, "headless", False)
        or os.environ.get("TRA_HEADLESS", "").strip() in {"1", "true", "yes"}
    )

    # P.77.A — promote --browser to the process-wide env seam so EVERY
    # surface honors it for this run (the boot open, the second-launch
    # surface, AND the tray's "Open Dashboard" — which otherwise only
    # sees the env var, not the flag).
    if getattr(args, "browser", False):
        os.environ["TRA_FORCE_BROWSER"] = "1"

    # P.104 — `bound_sock` is the listening socket the guard ACQUIRED and
    # holds until uvicorn takes it over. None means either an explicit
    # --port (deliberate second instance: uvicorn binds it itself) or that
    # another instance already owns 8765.
    bound_sock: socket.socket | None = None
    if args.port > 0:
        port = args.port
    else:
        port, bound_sock = _acquire_port(8765, host=args.host)
        if bound_sock is None:
            # An instance already owns 8765 (typically the Startup-folder
            # shortcut or the keep-alive task — both launch --no-browser,
            # so they own the port silently with no window).
            log.warning(
                "cli.instance_already_running",
                preferred=8765,
                note=(
                    "port 8765 is already bound — another TRA Trading "
                    "instance is running; not starting a duplicate engine "
                    "(pass --port to run a second instance deliberately)"
                ),
            )
            # P.76.G — a FOREGROUND launch (operator double-clicked the app
            # icon: no --no-browser, not headless) must still show the
            # dashboard rather than appearing to do nothing. Open the
            # browser to the running instance. A background --no-browser
            # relaunch (Startup shortcut / keep-alive) still exits quietly.
            if not args.no_browser and not headless:
                _open_running_instance(
                    args.host, port=8765,
                    force_browser=getattr(args, "browser", False),
                )
            return 0
    url = f"http://{args.host}:{port}"
    # P.99 — the exact URL every surface opens (…/?v=<release>), logged even
    # when no window opens (headless / --no-browser) so a launch-verify can
    # confirm it from the log.
    try:
        from app.app_window import versioned_url

        log.info("cli.dashboard_url", url=versioned_url(url))
    except Exception:  # noqa: BLE001 — logging only
        pass

    # 2. Bootstrap data dir + schema. P.90 C8 — this now runs AFTER the
    # single-instance port guard: the keep-alive relaunch (~12×/day)
    # used to run alembic against the LIVE DB from a second process
    # before discovering the port was owned and exiting. A duplicate
    # launch now exits without ever touching the database.
    try:
        boot = _bootstrap_data()
        log.info("cli.bootstrapped", **boot)
    except Exception as e:
        log.exception("cli.bootstrap_failed", err=str(e))
        # Bootstrap failure isn't necessarily fatal — uvicorn may still
        # start and the user gets a useful error in /api/health. Continue.

    # 3. Open the app window early so the user sees a "loading" page
    # rather than nothing while uvicorn boots.
    if not args.no_browser and not headless:
        _open_browser(
            url, host=args.host, port=port,
            force_browser=getattr(args, "browser", False),
        )

    # 4. Friendly stdout banner for users who launched from a terminal.
    print()
    print("  TRA Trading")
    print(f"  open: {url}")
    print("  press Ctrl+C to stop")
    print()

    # 5. Run uvicorn in-process. Factory mode means the lifespan kicks
    # in normally.
    #
    # P.41.M — construct a uvicorn.Server explicitly (instead of the
    # convenience `uvicorn.run(...)` wrapper) so we can hold a
    # reference and trigger `server.should_exit = True` from the
    # system-tray "Quit" menu item. The tray icon is the operator's
    # only quit path now that the CMD window is hidden.
    try:
        config = uvicorn.Config(
            "app.main:create_app",
            factory=True,
            host=args.host,
            port=port,
            log_level=args.log_level,
            access_log=False,
            lifespan="on",
        )
        server = uvicorn.Server(config)

        # P.78.A2 — ONE quit code path for the whole process: the tray's
        # "Quit" item AND the in-app Settings → Quit control (POST
        # /api/control/shutdown) both go through app.shutdown, which flips
        # this server's should_exit exactly like the P.41.M tray closure did.
        try:
            from app.shutdown import register_shutdown_handler

            register_shutdown_handler(
                lambda: setattr(server, "should_exit", True)
            )
        except Exception as sd_err:
            log.warning("shutdown.register_failed", err=str(sd_err))

        # P.99 INC-4 — watch for Windows ending the session (shutdown,
        # restart, sign-out, update restart) so the next boot can tell an
        # orderly shutdown from a crash. Its own hidden window and thread,
        # independent of the tray, so headless runs have it too.
        try:
            from app.win_session import start_session_watcher

            start_session_watcher()
        except Exception as ws_err:
            log.warning("win_session.start_failed", err=str(ws_err))

        # Spawn the system-tray icon. Best-effort: if pystray/PIL aren't
        # available, or the icon fails to construct, uvicorn still
        # boots. Operators can quit via Task Manager as a fallback.
        # P.55 — skipped entirely in headless mode (no display).
        if headless:
            log.info("tray.skipped_headless")
        else:
            try:
                from app import paths as _paths
                from app import tray as _tray

                def _on_tray_quit() -> None:
                    log.info("tray.quit_requested")
                    # P.78.A2 — route through the shared shutdown seam (falls
                    # back to the direct flip if registration failed above).
                    try:
                        from app.shutdown import request_shutdown

                        if request_shutdown():
                            return
                    except Exception:
                        pass
                    server.should_exit = True

                try:
                    _reports_dir = _paths.reports_output_dir()
                except Exception:
                    _reports_dir = None
                _tray.start_tray(
                    url=url,
                    log_dir=_paths.user_log_dir(),
                    on_quit=_on_tray_quit,
                    reports_dir=_reports_dir,
                )
            except Exception as tray_err:
                log.warning("tray.start_failed", err=str(tray_err))

        # P.104 — hand uvicorn the socket the single-instance guard already
        # bound, so the port is never released between the guard and the
        # listener. With no held socket (explicit --port) uvicorn binds as
        # before.
        server.run(sockets=[bound_sock] if bound_sock is not None else None)
    except KeyboardInterrupt:
        return 0
    except Exception as e:
        log.exception("cli.uvicorn_crashed", err=str(e))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
