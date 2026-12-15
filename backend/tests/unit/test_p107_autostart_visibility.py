"""P.107 — the host login behaviour, visible in the app that installed it.

The Quit dialog told the operator the bot "will stop trading until you
relaunch it". That was false: the installer registers two Windows Task
Scheduler jobs (`TRA Trading Keep-Alive` at logon and `… (2h)` every two
hours) plus a Startup-folder shortcut, and the 2-hourly one is an
UNCONDITIONAL relaunch — so a deliberate quit is undone silently within
hours. Grep found no reference to autostart or keep-alive anywhere in the
frontend: no status, no explanation, no off switch. The only documented
removal path was a command-line flag.

These pin the three properties that make the new surface trustworthy:
  1. an unreadable scheduler reports UNKNOWN, never "autostart is off" —
     claiming the host will not relaunch the app when we could not check
     is the same false negative the endpoint exists to remove;
  2. the note matches what is ACTUALLY installed (on this operator's
     machine the tasks are absent but the Startup shortcut is present, so
     "every two hours" would be its own small lie);
  3. the task names stay in lockstep with the CLI that registers them.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.api import autostart as mod


def _task(name: str, registered, next_run=None):
    return {
        "name": name,
        "registered": registered,
        "next_run": next_run,
        "status": None,
        "error": None,
    }


def test_task_names_match_the_cli_that_registers_them(monkeypatch):
    import cli

    assert mod.TASK_NAMES == (
        cli._AUTOSTART_TASK_NAME,
        cli._AUTOSTART_TASK_NAME + " (2h)",
    )


@pytest.mark.asyncio
async def test_an_unreadable_scheduler_is_unknown_not_off(monkeypatch):
    monkeypatch.setattr(mod, "_query_task", lambda n: _task(n, None))
    monkeypatch.setattr(
        mod, "_startup_shortcut", lambda: {"present": False, "path": None, "error": None}
    )
    out = await mod.get_autostart()
    assert out["enabled"] is None
    assert out["relaunches_while_signed_in"] is None


@pytest.mark.asyncio
async def test_shortcut_only_says_sign_in_not_every_two_hours(monkeypatch):
    # The operator's real state: no keep-alive tasks, Startup shortcut set.
    monkeypatch.setattr(mod, "_query_task", lambda n: _task(n, False))
    monkeypatch.setattr(
        mod,
        "_startup_shortcut",
        lambda: {"present": True, "path": r"C:\x\TRA Trading.lnk", "error": None},
    )
    out = await mod.get_autostart()
    assert out["enabled"] is True
    # Nothing brings it back WHILE signed in, so quitting holds until logon.
    assert out["relaunches_while_signed_in"] is False
    assert "sign-in" in out["note"]
    assert "two hours" not in out["note"]


@pytest.mark.asyncio
async def test_a_keep_alive_task_says_quitting_is_temporary(monkeypatch):
    monkeypatch.setattr(
        mod,
        "_query_task",
        lambda n: _task(n, n.endswith("(2h)"), "9/23/2026 2:00:00 AM"),
    )
    monkeypatch.setattr(
        mod, "_startup_shortcut", lambda: {"present": False, "path": None, "error": None}
    )
    out = await mod.get_autostart()
    assert out["enabled"] is True
    assert out["relaunches_while_signed_in"] is True
    assert "two hours" in out["note"]
    # ...and it points at the control that DOES survive a restart.
    assert "kill switch" in out["note"]


@pytest.mark.asyncio
async def test_nothing_installed_says_so_plainly(monkeypatch):
    monkeypatch.setattr(mod, "_query_task", lambda n: _task(n, False))
    monkeypatch.setattr(
        mod, "_startup_shortcut", lambda: {"present": False, "path": None, "error": None}
    )
    out = await mod.get_autostart()
    assert out["enabled"] is False
    assert "Nothing on this PC relaunches" in out["note"]


@pytest.mark.asyncio
async def test_disable_requires_confirmation():
    from fastapi import HTTPException

    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    with pytest.raises(HTTPException) as e:
        await mod.disable_autostart(mod.DisableIn(confirm=False), req)
    assert e.value.status_code == 400


@pytest.mark.asyncio
async def test_disable_audits_what_it_removed(monkeypatch):
    import sys

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        mod, "_startup_shortcut", lambda: {"present": False, "path": None, "error": None}
    )
    rows: list[dict] = []

    class _Audit:
        async def record(self, **kw):
            rows.append(kw)

    req = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(audit_logger=_Audit()))
    )
    out = await mod.disable_autostart(mod.DisableIn(confirm=True), req)
    assert out["ok"] is True
    assert set(out["removed"]) == set(mod.TASK_NAMES)
    # Changing the host's login behaviour is an operator action; it is audited.
    assert rows and rows[0]["action"] == "AUTOSTART_DISABLED"
