"""P.48 — `--install-autostart` / `--uninstall-autostart` CLI flags.

These register/remove a Windows Task Scheduler keep-alive job via
`schtasks`. The tests mock `subprocess.run` so they assert the right
command shape without touching the real Task Scheduler, and verify
the non-Windows skip path.
"""
from __future__ import annotations

import sys
from types import SimpleNamespace

import cli


def _ok_result():
    return SimpleNamespace(returncode=0, stdout="", stderr="")


def test_install_autostart_invokes_schtasks(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    calls = []

    def fake_run(cmd, capture_output=True, text=True):
        calls.append(cmd)
        return _ok_result()

    monkeypatch.setattr("subprocess.run", fake_run)
    rc = cli._install_autostart()
    assert rc == 0
    # At least one schtasks /Create with the keep-alive task name.
    flat = [" ".join(c) for c in calls]
    assert any("schtasks" in f and "/Create" in f for f in flat)
    assert any(cli._AUTOSTART_TASK_NAME in f for f in flat)
    # The logon trigger must be present.
    assert any("ONLOGON" in f for f in flat)


def test_install_autostart_returns_nonzero_on_failure(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")

    def fake_run(cmd, capture_output=True, text=True):
        # First (primary logon) registration fails.
        return SimpleNamespace(returncode=1, stdout="", stderr="denied")

    monkeypatch.setattr("subprocess.run", fake_run)
    assert cli._install_autostart() == 1


def test_install_autostart_skips_on_non_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    # Should not call subprocess at all.
    called = {"n": 0}

    def fake_run(*a, **k):  # pragma: no cover — must not be hit
        called["n"] += 1
        return _ok_result()

    monkeypatch.setattr("subprocess.run", fake_run)
    assert cli._install_autostart() == 1
    assert called["n"] == 0


def test_uninstall_autostart_deletes_tasks(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    calls = []

    def fake_run(cmd, capture_output=True, text=True):
        calls.append(cmd)
        return _ok_result()

    monkeypatch.setattr("subprocess.run", fake_run)
    rc = cli._uninstall_autostart()
    assert rc == 0
    flat = [" ".join(c) for c in calls]
    assert any("/Delete" in f and cli._AUTOSTART_TASK_NAME in f for f in flat)
