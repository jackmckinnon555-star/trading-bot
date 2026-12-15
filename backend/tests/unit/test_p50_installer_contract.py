"""P.99 Batch 6 — the installer contract.

Operator decision: the installer closes the already-open dashboard window
and reopens the new version. The window is a DETACHED Edge/Chrome ``--app``
process the server doesn't own, so stopping TraTrading.exe never reached it
and it kept running the old page. These pins keep the .iss honest:
the stop steps' order, a window match that can only ever hit the app's own
browser profile, the launch-after-install flags, the removal of an uninstall
step that never ran, and the install-source note the update check reads.

The .iss is Pascal Script; ISCC compiles it separately (the gate), and the
installer itself is never run here.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

ISS = Path(__file__).resolve().parents[3] / "installer" / "tra_trading.iss"


@pytest.fixture(scope="module")
def iss() -> str:
    return ISS.read_text(encoding="utf-8")


def _init_body(iss: str) -> str:
    return iss[iss.index("function InitializeSetup(): Boolean;"):]


def _window_section(iss: str) -> str:
    start = iss.index("// ─── P.99 — close the open dashboard window")
    end = iss.index("function KillRunningProcess(): Boolean;")
    return iss[start:end]


def test_pre_install_steps_run_in_order(iss):
    body = _init_body(iss)
    steps = [
        "StopKeepAliveTasks();",
        "WriteInstallerShutdownMarker();",
        "TryGracefulShutdown();",
        "CloseAppWindows();",
        "KillOk := KillRunningProcess();",
        "SweepStrayCopies();",
    ]
    positions = [body.index(step) for step in steps]
    assert positions == sorted(positions), dict(zip(steps, positions))


def test_the_app_process_is_killed_once(iss):
    assert _init_body(iss).count("KillRunningProcess();") == 1


def test_windows_are_found_by_profile_and_browser_signature(iss):
    assert (
        r"WHERE CommandLine LIKE ''%--user-data-dir=%\\TRA\\TRA Trading\\browser-profile%''"
        in iss
    )
    section = _window_section(iss)
    # Re-checked in Pascal: the process must be Edge or Chrome AND carry the
    # profile; the main process is picked out by --app= and no --type=.
    assert "IsAppWindowProcess(ProcName, CmdLine, MainOnly)" in section
    for needle in ("'msedge.exe'", "'chrome.exe'", "'--user-data-dir='", "'--app='", "'--type='"):
        assert needle in section, needle
    assert "SELECT ProcessId, Name, CommandLine" in section


def test_windows_are_never_matched_by_browser_name_alone(iss):
    # A name-only match would close the operator's own browser windows.
    section = _window_section(iss)
    assert "WHERE Name" not in section
    assert "/IM " not in section
    assert "(Pos(AppWindowProfile, Lower) > 0)" in section


def test_windows_get_a_graceful_close_then_a_bounded_force_close(iss):
    section = _window_section(iss)
    graceful = section.index("'/PID '")
    forced = section.index("'/F /T /PID '")
    assert graceful < forced
    assert "WaitedMs < 5000" in section
    # Never blocks the install.
    assert "except" in section[section.index("procedure CloseAppWindows();"):]


def test_the_dead_prior_uninstall_step_is_gone(iss):
    for gone in ("SilentUninstallPrior", "AppIdGuid", "GetUninstallStringFromRoot"):
        assert gone not in iss, gone


def test_the_app_id_is_unchanged(iss):
    # Changing it would register a second product in Add/Remove Programs.
    assert "AppId={{6F4D3B1E-7E51-4AAB-9B3A-TRADERBOT2026}}" in iss


def test_the_new_version_is_launched_after_install(iss):
    line = next(
        ln for ln in iss.splitlines() if 'Description: "Launch {#MyAppName}"' in ln
    )
    flags = line.split("Flags:", 1)[1]
    for flag in ("postinstall", "skipifsilent", "nowait"):
        assert flag in flags
    assert "unchecked" not in flags


def test_the_install_source_note_is_written_and_removed_on_uninstall(iss):
    from app.api import health as health_mod

    name = health_mod.INSTALLER_SOURCE_FILE
    code = iss[iss.index("procedure CurStepChanged(CurStep: TSetupStep);"):]
    assert "ssPostInstall" in code
    assert f"{{app}}\\{name}" in code
    assert "'source_dir='" in code
    assert "{src}" in code
    uninstall = iss.split("[UninstallDelete]", 1)[1].split("\n[", 1)[0]
    assert f'Type: files; Name: "{{app}}\\{name}"' in uninstall


@pytest.mark.skipif(sys.platform != "win32", reason="Windows per-user paths")
def test_the_matched_profile_is_the_app_windows_profile(iss):
    from app import app_window, paths

    m = re.search(r"AppWindowProfile\s*=\s*'([^']+)'", iss)
    assert m, "AppWindowProfile constant missing"
    needle = m.group(1)
    assert needle == needle.lower()
    # The installed app's window profile: <per-user data dir>\browser-profile.
    default_profile = os.path.join(str(paths._platform_data_dir()), "browser-profile")
    assert default_profile.lower().endswith(needle)
    assert app_window._profile_dir().endswith(os.sep + "browser-profile")


def test_install_never_auto_opens_the_readme(iss):
    """P.105 — Inno's `isreadme` makes Setup OPEN the file when the install
    finishes, with whatever the shell associates with `.md`. On a machine
    with an editor installed that is the editor, so every upgrade popped
    VS Code open beside the dashboard. The README still ships; it just must
    not launch anything.
    """
    # Directives only — the comment above the line explains the flag by name.
    directives = "\n".join(
        ln for ln in iss.splitlines() if not ln.lstrip().startswith(";")
    )
    assert "isreadme" not in directives
    # ...and it is still installed, so nothing was lost by dropping it.
    assert 'DestName: "README.md"' in directives


def test_install_launches_only_the_app(iss):
    """Nothing in [Run] may open a document — the launch entry is the app
    itself, and the keep-alive registration is a hidden self-call."""
    run = iss[iss.index("[Run]"):]
    run = run[: run.index("[UninstallRun]")]
    for line in run.splitlines():
        line = line.strip()
        if not line.startswith("Filename:"):
            continue
        assert "{#MyAppExeName}" in line, f"[Run] opens something else: {line}"
