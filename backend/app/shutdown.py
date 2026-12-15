"""P.78.A2 — process shutdown seam shared by the tray and the API.

The standalone app window (P.77.A) made "how do I quit?" a real question:
closing the Edge ``--app`` window never touches the server (deliberately —
DETACHED_PROCESS), so before this module the ONLY quit path was the system
tray, wired as a closure over the uvicorn ``Server`` inside ``cli.py``.
``POST /api/control/shutdown`` (the in-app Quit control) needs the same
lever, and the two must never drift — so ``cli.py`` registers ONE handler
here and both the tray and the endpoint call :func:`request_shutdown`.

A module-level global is correct here: the uvicorn factory app runs in the
same process as ``cli.py`` (single-operator desktop app, one server per
process). Cloud/headless deployments that boot uvicorn directly never
register a handler, so the endpoint honestly reports 503 instead of
pretending it can stop a process it doesn't own.
"""
from __future__ import annotations

import threading
from collections.abc import Callable

import structlog

log = structlog.get_logger("shutdown")

_handler: Callable[[], None] | None = None

# P.99 INC-4 — set by the lifespan teardown right after it persists
# `clean_shutdown = True`. When Windows ends the session, app/win_session.py
# asks for a shutdown and waits on this (bounded) so the clean flag usually
# lands before Windows terminates the process.
teardown_done = threading.Event()


def register_shutdown_handler(cb: Callable[[], None]) -> None:
    """Install the process-wide shutdown callback (cli.py, once per boot)."""
    global _handler
    _handler = cb


def has_shutdown_handler() -> bool:
    """True when this process registered a shutdown handler (cli.py boot).

    The API checks this BEFORE writing its audit row so a headless/cloud
    instance's 503 never leaves a misleading "app quit" row in the trail.
    """
    return _handler is not None


def request_shutdown() -> bool:
    """Trigger a graceful server shutdown.

    Returns True when a handler was registered and invoked; False when no
    handler exists (headless/cloud boot, or unit tests) — callers surface
    that honestly instead of claiming the app quit.
    """
    if _handler is None:
        log.warning("shutdown.no_handler_registered")
        return False
    try:
        _handler()
    except Exception:
        log.exception("shutdown.handler_failed")
        return False
    log.info("shutdown.requested")
    return True
