"""P.41.M — System-tray icon for the TRA Trading windowed exe.

Background
----------

P.41.M flipped the PyInstaller spec to `console=False` so non-technical
operators no longer see a CMD window flash open behind the dashboard.
The trade-off: without the console there's no obvious way to quit the
app — closing the app window (P.77.A) leaves the FastAPI process
running until quit here, via the dashboard's Settings → Quit TRA
Trading (P.78.A2 — same shutdown lever), or Task Manager / reboot.

This module spawns a minimal pystray system-tray icon in a daemon
thread with four menu items:

    1. Open Dashboard      — reopens the standalone app window (or a
                             browser tab fallback) at http://127.0.0.1:<port>/
    2. Open Reports Folder — opens the Desktop reports folder (P.48)
    3. View Log Folder     — opens %LOCALAPPDATA%\\TRA\\TRA Trading\\Logs in Explorer
    4. Quit                — routes through app.shutdown.request_shutdown
                             so cli.py flips `server.should_exit = True`
                             on the running uvicorn.Server.

The icon never blocks startup: failures inside the daemon are logged
and swallowed so uvicorn boots regardless. The operator can always
still kill the process via Task Manager if the tray fails to
materialize on a stripped-down Windows install.

Design notes
------------

- The icon image is generated PROGRAMMATICALLY with PIL at runtime
  (P.72: the TRA candlestick mark on a dark rounded square) rather
  than decoded from an embedded base64 PNG. P.41.N: the earlier base64 blob was malformed
  — `Image.open()` parses a PNG header lazily so a truncated IDAT
  chunk slips past construction, then pystray's later `image.save()`
  serialization raised `OSError: broken data stream`. Drawing the
  image in memory with `Image.new` + `ImageDraw` is guaranteed valid
  — no stream parsing, nothing to truncate.
- `pystray.Icon.run_detached()` is NOT used; we spawn our own daemon
  thread that calls `icon.run()` (blocking inside the thread) so that
  shutdown cleanly stops the icon when the main process exits.
- The "View Log Folder" item is OS-agnostic: it uses `os.startfile`
  on Windows, `subprocess.run(["open", ...])` on macOS, and
  `subprocess.run(["xdg-open", ...])` on Linux.
"""
from __future__ import annotations

import logging
import os
import platform
import subprocess
import threading
import webbrowser
from pathlib import Path
from typing import Callable

log = logging.getLogger("tray")


def _open_log_folder(log_dir: Path) -> None:
    """Open the log directory in the OS file manager. Best-effort."""
    if not log_dir.exists():
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            log.warning("tray.log_folder_create_failed", extra={"path": str(log_dir)})
            return
    try:
        if platform.system() == "Windows":
            os.startfile(str(log_dir))  # type: ignore[attr-defined]
        elif platform.system() == "Darwin":
            subprocess.run(["open", str(log_dir)], check=False)
        else:
            subprocess.run(["xdg-open", str(log_dir)], check=False)
    except Exception as e:
        log.warning("tray.log_folder_open_failed", extra={"err": str(e)})


def _load_icon_image() -> "object | None":
    """Build the tray icon image programmatically with PIL.

    P.41.N — the image is drawn IN MEMORY. A fully-materialised
    `Image.new` + `ImageDraw` bitmap is guaranteed valid; pystray can
    serialize it without the "broken data stream" failure the earlier
    embedded-base64-PNG path hit. Returns None if PIL is unavailable
    (pystray needs it).

    P.72 — draws the TRA Trading mark: three ascending candlesticks
    (cyan, cyan, breakout green) with an amber trend line behind them.
    Geometry mirrors the canonical 32-unit grid in
    `scripts/gen_logo_assets.py` / `frontend/public/favicon.svg` but is
    kept INLINE here on purpose — the tray must stay self-contained
    (zero imports beyond PIL) per its reliability design.
    """
    try:
        from PIL import Image, ImageDraw  # type: ignore[import-not-found]
    except ImportError:
        log.warning("tray.pil_unavailable")
        return None
    try:
        size = 64   # crisp on high-DPI taskbars; pystray downscales
        ss = 256    # 4x supersample, LANCZOS-downscaled for smooth edges
        k = ss / 32.0  # canonical 32-unit grid -> supersampled pixels
        bg = (10, 10, 10, 255)         # #0a0a0a (matches the favicon)
        cyan = (74, 214, 255, 255)     # #4ad6ff
        green = (46, 204, 113, 255)    # #2ecc71 breakout candle
        amber = (245, 166, 35, 255)    # #f5a623 trend line
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([0, 0, ss - 1, ss - 1], radius=5 * k, fill=bg)
        # Amber trend line + arrowhead, BEHIND the candles.
        pts = [(4 * k, 26 * k), (13 * k, 19 * k), (19 * k, 21 * k), (28 * k, 6 * k)]
        draw.line(pts, fill=amber, width=round(2 * k), joint="curve")
        r = k  # round caps on the endpoints
        for x, y in (pts[0], pts[-1]):
            draw.ellipse([x - r, y - r, x + r, y + r], fill=amber)
        draw.polygon(
            [(28 * k, 6 * k), (27.5 * k, 10.6 * k), (24.2 * k, 8.6 * k)], fill=amber
        )
        # Candles: (body box, wick box, color) on the 32-grid.
        candles = (
            ((5, 18, 10, 25), (6.75, 16, 8.25, 27), cyan),
            ((13.5, 12, 18.5, 20), (15.25, 10, 16.75, 22), cyan),
            ((22, 5, 27, 14), (23.75, 3, 25.25, 16), green),
        )
        for body, wick, color in candles:
            draw.rounded_rectangle(
                [c * k for c in wick], radius=0.75 * k, fill=color
            )
            draw.rounded_rectangle(
                [c * k for c in body], radius=1 * k, fill=color
            )
        img = img.resize((size, size), Image.LANCZOS)
        # Force full materialisation so downstream save()/copy() never
        # has to lazily re-read a stream.
        img.load()
        return img
    except Exception as e:
        log.warning("tray.icon_build_failed", extra={"err": str(e)})
        return None


def _build_icon(
    url: str,
    log_dir: Path,
    on_quit: Callable[[], None],
    reports_dir: Path | None = None,
) -> "object | None":
    """Construct a pystray.Icon with the menu items. Returns None on
    any failure (caller treats as "tray unavailable")."""
    try:
        import pystray  # type: ignore[import-not-found]
    except ImportError:
        log.warning("tray.pystray_unavailable")
        return None

    image = _load_icon_image()
    if image is None:
        return None

    def _on_open(_icon: "object", _item: "object") -> None:
        # P.77.A — prefer the standalone app window (Edge/Chrome --app
        # mode; own window + taskbar entry); any failure falls back to
        # the plain browser tab so "Open Dashboard" can never dead-end.
        try:
            from app.app_window import open_dashboard

            open_dashboard(url)
        except Exception:
            try:
                webbrowser.open(url)
            except Exception as e:
                log.warning(
                    "tray.open_dashboard_failed", extra={"err": str(e)}
                )

    def _on_logs(_icon: "object", _item: "object") -> None:
        _open_log_folder(log_dir)

    def _on_reports(_icon: "object", _item: "object") -> None:
        # P.48 — open the auto-written report files folder
        # (~/Desktop/TRA Trading Reports/). Resolve lazily so the
        # path is always current even if it was created after boot.
        target = reports_dir
        if target is None:
            try:
                from app import paths as _p

                target = _p.reports_output_dir()
            except Exception as e:
                log.warning("tray.reports_resolve_failed", extra={"err": str(e)})
                return
        _open_log_folder(target)

    def _on_quit(icon: "object", _item: "object") -> None:
        try:
            icon.stop()  # type: ignore[attr-defined]
        except Exception:
            pass
        try:
            on_quit()
        except Exception as e:
            log.warning("tray.on_quit_callback_failed", extra={"err": str(e)})

    menu = pystray.Menu(
        pystray.MenuItem("Open Dashboard", _on_open, default=True),
        pystray.MenuItem("Open Reports Folder", _on_reports),
        pystray.MenuItem("View Log Folder", _on_logs),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit TRA Trading", _on_quit),
    )
    return pystray.Icon("tra_trading", image, "TRA Trading", menu)


# P.90 B9 — module-level handle so the lifespan alert fan-out (same
# process; uvicorn runs inside cli.py) can raise a toast without holding a
# reference to the icon object.
_ICON = None


def notify(title: str, message: str) -> bool:
    """Best-effort Windows toast via the tray icon. Never raises; returns
    False when the tray isn't running (headless / dev / crashed)."""
    icon = _ICON
    if icon is None:
        return False
    try:
        icon.notify(str(message)[:220], title=str(title)[:60])
        return True
    except Exception as e:
        log.warning("tray.notify_failed", extra={"err": str(e)})
        return False


def start_tray(
    *,
    url: str,
    log_dir: Path,
    on_quit: Callable[[], None],
    reports_dir: Path | None = None,
) -> threading.Thread | None:
    """Spawn the system-tray icon in a daemon thread. Returns the
    thread handle (or None if the tray couldn't be constructed)."""
    global _ICON
    icon = _build_icon(url, log_dir, on_quit, reports_dir)
    if icon is None:
        return None
    _ICON = icon

    def _run() -> None:
        try:
            icon.run()  # type: ignore[attr-defined]
        except Exception as e:
            log.warning("tray.run_loop_crashed", extra={"err": str(e)})

    t = threading.Thread(target=_run, name="tra-trading-tray", daemon=True)
    t.start()
    log.info("tray.started", extra={"url": url, "log_dir": str(log_dir)})
    return t
