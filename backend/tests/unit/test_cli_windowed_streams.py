"""P.41.N — windowed-build standard-stream guard.

Regression context: P.41.M flipped the PyInstaller spec to
`console=False`. In a windowed build Python sets `sys.stdout`,
`sys.stderr`, and `sys.stdin` to None — there is no console. Two
unguarded call sites then crashed the app on launch:

  * `logging.basicConfig(stream=sys.stdout)`  → None.write AttributeError
  * the `print()` startup banner in cli.py    → "lost sys.stdout"

`cli._ensure_std_streams()` rebinds any None stream to an
os.devnull-backed file object so every downstream `print()` /
`basicConfig` / `input()` becomes a harmless no-op. These tests
simulate the windowed condition and verify the guard holds.
"""
from __future__ import annotations

import logging
import sys

import cli


def test_ensure_std_streams_rebinds_none_streams(monkeypatch):
    """With all three std streams None, _ensure_std_streams rebinds
    each to a usable file object."""
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(sys, "stdin", None)

    cli._ensure_std_streams()

    assert sys.stdout is not None
    assert sys.stderr is not None
    assert sys.stdin is not None
    # stdout/stderr must be writable; stdin must be readable.
    assert sys.stdout.writable()
    assert sys.stderr.writable()
    assert sys.stdin.readable()


def test_print_after_rebind_does_not_raise(monkeypatch):
    """A `print()` call after the rebind must not raise — this is the
    exact crash p41.4.5 shipped with (the startup banner)."""
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    cli._ensure_std_streams()
    # Mirrors cli.py's startup banner block.
    print()
    print("  TRA Trading")
    print("  open: http://127.0.0.1:8765")
    print("  press Ctrl+C to stop")


def test_basicconfig_after_rebind_emits(monkeypatch):
    """logging.basicConfig(stream=sys.stdout) + an emit must not raise
    after the rebind."""
    monkeypatch.setattr(sys, "stdout", None)
    cli._ensure_std_streams()
    # Fresh logger so we don't disturb the root config other tests use.
    handler = logging.StreamHandler(stream=sys.stdout)
    logger = logging.getLogger("test_cli_windowed_streams.emit")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        logger.info("windowed-mode log line")  # must not raise
    finally:
        logger.removeHandler(handler)


def test_ensure_std_streams_noop_when_streams_present():
    """When the streams already exist (dev / test runner), the guard
    is a no-op — it must NOT replace real streams."""
    before_out = sys.stdout
    before_err = sys.stderr
    cli._ensure_std_streams()
    assert sys.stdout is before_out
    assert sys.stderr is before_err
