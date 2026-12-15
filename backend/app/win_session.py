"""P.99 INC-4 — notice when Windows ends the session.

Windows ends a session (shutdown, restart, sign-out, update restart) by sending
WM_QUERYENDSESSION and then WM_ENDSESSION to every top-level window, and
terminates the process soon after. TRA Trading has no visible window of its own
(the dashboard lives in a separate browser process), so without this module the
process simply vanished: the lifespan teardown that persists
`clean_shutdown = True` never completed, and the next boot raised the CRITICAL
PROCESS_RESTART_UNEXPECTED alert for an orderly shutdown.

A hidden top-level window on its own daemon thread (independent of the tray, so
a headless run has it too) handles WM_ENDSESSION:

  1. write a small fsync'd marker {pid, at, lparam_flags} to the data folder;
  2. ask the server to shut down (the same seam the tray's Quit uses);
  3. wait at most TEARDOWN_WAIT_S for the teardown to persist the clean flag.

The next boot consumes the marker (pid-matched) and records the WARN-class
PROCESS_RESTART_AFTER_OS_SESSION_END. Power loss, a host crash or the app dying
leave no marker and stay CRITICAL.

Windows only; a no-op elsewhere and inside pytest. The message handling lives in
`handle_end_session`, a plain function, so it is tested without a window.
"""
from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable
from datetime import UTC, datetime

import structlog

log = structlog.get_logger("win_session")

WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
ENDSESSION_CLOSEAPP = 0x00000001
ENDSESSION_CRITICAL = 0x40000000
ENDSESSION_LOGOFF = 0x80000000
TEARDOWN_WAIT_S = 4.0
_ERROR_CLASS_ALREADY_EXISTS = 1410
_WS_POPUP = 0x80000000
_CLASS_NAME = "TRATradingSessionWatcher"

_thread: threading.Thread | None = None


def describe_flags(flags: int) -> str:
    """Plain words for WM_ENDSESSION's lParam."""
    parts: list[str] = []
    if flags & ENDSESSION_LOGOFF:
        parts.append("sign-out")
    if flags & ENDSESSION_CLOSEAPP:
        parts.append("app restart for an update")
    if flags & ENDSESSION_CRITICAL:
        parts.append("forced")
    return ", ".join(parts) if parts else "shutdown or restart"


def handle_end_session(
    wparam: int,
    lparam: int,
    *,
    write_marker: Callable[..., None],
    request_shutdown: Callable[[], bool],
    teardown_done: threading.Event,
    pid: int | None = None,
    wait_s: float = TEARDOWN_WAIT_S,
) -> bool:
    """Handle WM_ENDSESSION. Returns True when the session is ending and the
    marker was written. wParam FALSE means the end of session was cancelled.
    Never raises."""
    if not wparam:
        log.info("win_session.end_session_cancelled")
        return False
    flags = int(lparam) & 0xFFFFFFFF
    written = False
    try:
        write_marker(
            pid=int(pid if pid is not None else os.getpid()),
            lparam_flags=flags,
            at=datetime.now(UTC).isoformat(),
        )
        written = True
    except Exception as e:  # noqa: BLE001
        log.warning("win_session.marker_write_err", err=str(e))
    log.warning("win_session.session_ending", flags=flags, kind=describe_flags(flags))
    try:
        request_shutdown()
    except Exception as e:  # noqa: BLE001
        log.warning("win_session.shutdown_request_err", err=str(e))
    finished = teardown_done.wait(max(0.0, float(wait_s)))
    log.info("win_session.teardown_wait_done", finished=finished)
    return written


def _run_window(
    *,
    write_marker: Callable[..., None],
    request_shutdown: Callable[[], bool],
    teardown_done: threading.Event,
) -> None:
    """Create the hidden window and pump its messages (blocks)."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    lresult = ctypes.c_ssize_t
    wndproc_t = ctypes.WINFUNCTYPE(
        lresult, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", wndproc_t),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    user32.DefWindowProcW.restype = lresult
    user32.DefWindowProcW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    ]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
    ]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = lresult
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]

    def _wndproc(hwnd, msg, wparam, lparam):
        try:
            if msg == WM_QUERYENDSESSION:
                log.info(
                    "win_session.query_end_session",
                    flags=int(lparam) & 0xFFFFFFFF,
                )
                return 1  # allow the session to end
            if msg == WM_ENDSESSION:
                handle_end_session(
                    wparam,
                    lparam,
                    write_marker=write_marker,
                    request_shutdown=request_shutdown,
                    teardown_done=teardown_done,
                )
                return 0
        except Exception:  # noqa: BLE001 — a handler bug must not crash the pump
            log.exception("win_session.wndproc_err")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    proc = wndproc_t(_wndproc)  # keep a reference for the window's lifetime
    hinst = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW()
    wc.lpfnWndProc = proc
    wc.hInstance = hinst
    wc.lpszClassName = _CLASS_NAME
    if not user32.RegisterClassW(ctypes.byref(wc)):
        err = ctypes.get_last_error()
        if err != _ERROR_CLASS_ALREADY_EXISTS:
            log.warning("win_session.register_class_failed", err=err)
            return
    hwnd = user32.CreateWindowExW(
        0, _CLASS_NAME, "TRA Trading session watcher", _WS_POPUP,
        0, 0, 0, 0, None, None, hinst, None,
    )
    if not hwnd:
        log.warning("win_session.create_window_failed", err=ctypes.get_last_error())
        return
    log.info("win_session.started")
    msg = wintypes.MSG()
    while True:
        r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
        if r == 0 or r == -1:
            break
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    _ = proc  # the callback must outlive the loop


def start_session_watcher() -> threading.Thread | None:
    """Start the watcher thread once per process. Returns None when not on
    Windows, inside pytest, or disabled with TRA_WIN_SESSION_DISABLED=1."""
    global _thread
    if sys.platform != "win32" or "pytest" in sys.modules:
        return None
    if os.environ.get("TRA_WIN_SESSION_DISABLED", "").strip() == "1":
        return None
    if _thread is not None and _thread.is_alive():
        return _thread

    from app import paths, shutdown

    def _target() -> None:
        try:
            _run_window(
                write_marker=paths.write_os_session_end_marker,
                request_shutdown=shutdown.request_shutdown,
                teardown_done=shutdown.teardown_done,
            )
        except Exception:  # noqa: BLE001
            log.exception("win_session.thread_err")

    _thread = threading.Thread(target=_target, name="tra-win-session", daemon=True)
    _thread.start()
    return _thread
