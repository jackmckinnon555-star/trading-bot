"""P.41.N — logging_setup defensive stream selection.

`setup_logging()` calls `logging.basicConfig(stream=...)`. In a
windowed PyInstaller build `sys.stdout` is None; passing it straight
through builds a StreamHandler that raises on first emit. The
defensive fallback walks stdout → stderr → NullHandler so logging
configuration never crashes regardless of the std-stream state.
"""
from __future__ import annotations

import logging
import sys

from app.logging_setup import setup_logging


def test_setup_logging_handles_none_stdout(monkeypatch):
    """setup_logging() must not raise when sys.stdout is None — it
    falls back to stderr."""
    monkeypatch.setattr(sys, "stdout", None)
    # stderr is still real here, so the fallback path uses it.
    setup_logging()
    logging.getLogger("test_logging_setup.fallback").info("ok")


def test_setup_logging_handles_none_stdout_and_stderr(monkeypatch):
    """When BOTH stdout and stderr are None (full windowed build),
    setup_logging() falls back to a NullHandler and still does not
    raise on emit."""
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    setup_logging()
    logging.getLogger("test_logging_setup.nullhandler").info("ok")
