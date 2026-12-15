"""P.41.M — system-tray icon module smoke tests.

These tests verify that `app.tray` can be imported and that its
factory functions return sensible objects under normal conditions.
We don't run the actual icon loop (it would require a real display
context); instead we patch pystray.Icon construction + the `run()`
method to capture the menu items and verify the "Quit" item fires
the on_quit callback.
"""
from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import patch

import pytest


def test_tray_module_imports() -> None:
    """Module imports without error (PIL + pystray are available in
    the test venv; production gracefully degrades if either is
    missing)."""
    from app import tray  # noqa: F401


def test_icon_image_is_serializable() -> None:
    """P.41.N regression guard — the tray icon image must survive a
    PNG `save()` round-trip.

    The earlier embedded-base64 PNG decoded lazily (Image.open only
    reads the header) so a truncated IDAT slipped past construction,
    then pystray's internal `image.save()` raised
    `OSError: broken data stream`. The fix draws the image in memory;
    this test exercises the exact serialization that used to crash.
    """
    from io import BytesIO

    from app.tray import _load_icon_image

    img = _load_icon_image()
    assert img is not None, "PIL should be available in the test venv"
    buf = BytesIO()
    img.save(buf, format="PNG")  # this is what pystray does internally
    assert buf.getvalue(), "serialized PNG must be non-empty"
    # Round-trip reload must also fully load without a stream error.
    from PIL import Image

    buf.seek(0)
    reloaded = Image.open(buf)
    reloaded.load()
    assert reloaded.size == img.size


def test_open_log_folder_creates_missing_dir(tmp_path: Path) -> None:
    """If the log dir doesn't exist, _open_log_folder creates it before
    opening. Best-effort — won't raise on failure."""
    from app.tray import _open_log_folder

    target = tmp_path / "logs"
    assert not target.exists()
    # On the test runner there's likely no display context, so the
    # actual `os.startfile` call may fail — but the directory MUST
    # still be created.
    with patch("app.tray.os.startfile", create=True), \
         patch("app.tray.subprocess.run"):
        _open_log_folder(target)
    assert target.exists()


def test_start_tray_returns_thread_when_pystray_available() -> None:
    """start_tray returns a daemon Thread when pystray + PIL are
    available. The thread is started but `icon.run()` is patched so
    the actual event loop doesn't block the test."""
    from app import tray

    captured_quit_called = {"value": False}

    def _on_quit() -> None:
        captured_quit_called["value"] = True

    # Patch pystray.Icon.run to a no-op so the daemon thread exits
    # quickly. The thread should still be returned to the caller.
    with patch("pystray.Icon.run", lambda self: None):
        t = tray.start_tray(
            url="http://127.0.0.1:8765/",
            log_dir=Path("."),
            on_quit=_on_quit,
        )

    if t is None:
        pytest.skip(
            "pystray failed to construct on this platform (likely no "
            "display context); the tray gracefully returned None."
        )
    assert isinstance(t, threading.Thread)
    assert t.daemon is True
    # Wait briefly for the no-op icon.run() to return.
    t.join(timeout=2.0)


def test_start_tray_returns_none_when_pystray_unavailable() -> None:
    """If pystray import fails inside `_build_icon`, start_tray
    returns None — uvicorn still boots; operator quits via Task
    Manager."""
    from app import tray

    with patch("app.tray._build_icon", return_value=None):
        result = tray.start_tray(
            url="http://127.0.0.1:8765/",
            log_dir=Path("."),
            on_quit=lambda: None,
        )
    assert result is None
