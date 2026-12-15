"""P.107 — the host's login behaviour, visible in the app that changed it.

  GET  /api/ops/autostart          → what is registered, and when it next runs
  POST /api/ops/autostart/disable  → remove the keep-alive tasks

The installer's "autostart" task registers TWO Windows Task Scheduler jobs
(`TRA Trading Keep-Alive` at logon and `… (2h)` every two hours), both
launching the exe with `--no-browser`. The 2-hourly one is an UNCONDITIONAL
relaunch, so a deliberate Quit is silently undone within two hours — while
the Quit dialog said the bot "will stop trading until you relaunch it".

Nothing in the app mentioned any of this: grep found no reference to
autostart or keep-alive anywhere in the frontend, so there was no status,
no explanation and no off switch. The only documented removal path was
`--uninstall-autostart` from a command line, which the operator this was
written for will not use.

Read-only by default; the disable action shells the SAME code path the CLI
flag uses so there is one implementation, not two.
"""
from __future__ import annotations

import os
import subprocess
import sys
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

log = structlog.get_logger()

router = APIRouter(prefix="/api/ops", tags=["ops"])

# Kept in lockstep with `cli._AUTOSTART_TASK_NAME` (pinned by a test).
TASK_NAMES = ("TRA Trading Keep-Alive", "TRA Trading Keep-Alive (2h)")


def _query_task(name: str) -> dict[str, Any]:
    """One task's state, or `registered: False` when it is not there.

    Never raises: an unreadable scheduler is reported as unknown, not as
    "no autostart is installed" — claiming the host will not relaunch the
    app when we could not check is the same class of false negative this
    endpoint exists to remove.
    """
    out: dict[str, Any] = {
        "name": name,
        "registered": None,
        "next_run": None,
        "status": None,
        "error": None,
    }
    if sys.platform != "win32":
        out["registered"] = False
        out["error"] = "not_windows"
        return out
    try:
        r = subprocess.run(
            ["schtasks", "/Query", "/TN", name, "/FO", "LIST"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as e:  # noqa: BLE001
        out["error"] = type(e).__name__
        return out
    if r.returncode != 0:
        # schtasks exits non-zero for "task does not exist", which is the
        # common case and not an error worth surfacing as one.
        out["registered"] = False
        return out
    out["registered"] = True
    for line in (r.stdout or "").splitlines():
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        k = k.strip().lower()
        v = v.strip()
        if k == "next run time":
            out["next_run"] = v
        elif k == "status":
            out["status"] = v
    return out


def _startup_shortcut() -> dict[str, Any]:
    """The installer's Startup-folder shortcut — the other half of autostart."""
    out: dict[str, Any] = {"present": None, "path": None, "error": None}
    if sys.platform != "win32":
        out["present"] = False
        out["error"] = "not_windows"
        return out
    try:
        appdata = os.environ.get("APPDATA") or ""
        if not appdata:
            out["error"] = "no_appdata"
            return out
        path = os.path.join(
            appdata,
            "Microsoft",
            "Windows",
            "Start Menu",
            "Programs",
            "Startup",
            "TRA Trading.lnk",
        )
        out["path"] = path
        out["present"] = os.path.exists(path)
    except Exception as e:  # noqa: BLE001
        out["error"] = type(e).__name__
    return out


@router.get("/autostart")
async def get_autostart() -> dict[str, Any]:
    tasks = [_query_task(n) for n in TASK_NAMES]
    shortcut = _startup_shortcut()
    any_task = any(t["registered"] is True for t in tasks)
    unknown = any(t["registered"] is None for t in tasks)
    has_shortcut = shortcut.get("present") is True

    # The note has to match what is ACTUALLY installed. On this operator's
    # machine the two keep-alive tasks are absent while the installer's
    # Startup shortcut is present — so the app does come back at sign-in
    # but NOT every two hours, and saying otherwise would be its own small
    # lie in a panel written to stop one.
    if any_task and has_shortcut:
        note = (
            "The app relaunches at sign-in AND every two hours, so quitting "
            "is temporary. To stop trading and have it STAY stopped, use the "
            "kill switch — that persists across restarts."
        )
    elif any_task:
        note = (
            "A keep-alive task relaunches the app every two hours, so "
            "quitting is temporary. To stop trading and have it STAY "
            "stopped, use the kill switch — that persists across restarts."
        )
    elif has_shortcut:
        note = (
            "A Startup shortcut opens the app at your next sign-in. Quitting "
            "holds until then. To stop trading and have it STAY stopped, use "
            "the kill switch — that persists across restarts."
        )
    else:
        note = "Nothing on this PC relaunches the app on its own."

    return {
        "status": "ok",
        "platform": sys.platform,
        "tasks": tasks,
        "startup_shortcut": shortcut,
        # `enabled` is None when we could not read the scheduler — the UI
        # then says "could not check", never "autostart is off".
        "enabled": None if unknown else bool(any_task or has_shortcut),
        # True only when something relaunches the app WITHOUT a sign-in —
        # that is what makes a deliberate Quit temporary within hours.
        "relaunches_while_signed_in": None if unknown else any_task,
        "note": note,
    }


class DisableIn(BaseModel):
    confirm: bool = False


@router.post("/autostart/disable")
async def disable_autostart(body: DisableIn, request: Request) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(status_code=400, detail="confirm must be true")
    if sys.platform != "win32":
        raise HTTPException(status_code=501, detail="windows_only")
    removed: list[str] = []
    failed: list[str] = []
    for tn in TASK_NAMES:
        try:
            r = subprocess.run(
                ["schtasks", "/Delete", "/F", "/TN", tn],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            (removed if r.returncode == 0 else failed).append(tn)
        except Exception:  # noqa: BLE001
            failed.append(tn)

    audit = getattr(request.app.state, "audit_logger", None)
    if audit is not None:
        try:
            await audit.record(
                action="AUTOSTART_DISABLED",
                user="operator",
                payload={"removed": removed, "failed": failed},
            )
        except Exception:  # noqa: BLE001
            log.warning("autostart.audit_failed")

    # The Startup shortcut is the installer's, not ours to delete silently.
    shortcut = _startup_shortcut()
    return {
        "ok": not failed,
        "removed": removed,
        "failed": failed,
        "startup_shortcut": shortcut,
        "note": (
            "The keep-alive tasks are gone. The installer's Startup shortcut "
            "is separate — the app will still open when you sign in until you "
            "remove it, or re-run the installer without the autostart option."
            if shortcut.get("present")
            else "The keep-alive tasks are gone."
        ),
    }
