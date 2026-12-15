"""P.97 — an installer-initiated replacement is not a crash.

Since P.95, a boot that finds `clean_shutdown` False fires the CRITICAL
`PROCESS_RESTART_UNEXPECTED` audit + incident. But the Inno installer's
pre-install `taskkill /F` ends the process before the lifespan teardown
can persist the clean flag, so EVERY upgrade read as a crash on the
operator's first post-install boot (observed live on the p49.4 install,
2026-09-01T13:55:30Z).

Two-part fix:
  1. (installer) graceful-shutdown POST before the taskkill — the app
     then persists `clean_shutdown = True` itself; and
  2. (backend, tested here) a one-shot marker file the installer writes
     before any stop attempt. The next boot consumes it and, when the
     taskkill path won anyway, records the INFO-class
     `PROCESS_RESTART_BY_INSTALLER` instead of the CRITICAL action.

The marker is one-shot BY CONSTRUCTION — deleted on every boot that
finds it, honored only when fresh — so it can never linger and mask a
later, genuine crash.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from app.paths import (
    consume_installer_shutdown_marker,
    installer_shutdown_marker_path,
)

# ═════════════ 1. the consumption helper ═════════════


def test_absent_marker_reports_false():
    """The normal boot: no installer ran — nothing to consume."""
    assert not installer_shutdown_marker_path().exists()
    assert consume_installer_shutdown_marker() is False


def test_fresh_marker_is_honored_and_deleted():
    p = installer_shutdown_marker_path()
    p.write_text("2026-09-01 13:55:30")

    assert consume_installer_shutdown_marker() is True
    assert not p.exists(), "the marker must be consumed, not just read"


def test_marker_is_one_shot():
    """A second boot after the same install must NOT be downgraded —
    otherwise one install could mask a real crash that follows it."""
    installer_shutdown_marker_path().write_text("x")

    assert consume_installer_shutdown_marker() is True
    assert consume_installer_shutdown_marker() is False


def test_stale_marker_is_deleted_but_not_honored():
    """A marker can outlive its install only if the installer aborted
    between writing it and stopping the app. Honoring it days later
    could downgrade a genuine crash, so stale → delete AND refuse."""
    p = installer_shutdown_marker_path()
    p.write_text("x")
    stale = time.time() - (25 * 3600)  # older than the 24h window
    os.utime(p, (stale, stale))

    assert consume_installer_shutdown_marker() is False
    assert not p.exists(), "stale markers must still be cleaned up"


def test_marker_lives_in_the_user_data_dir():
    """The installer writes to %LOCALAPPDATA%\\TRA\\TRA Trading (the
    platformdirs default) — the backend must resolve the SAME location
    via user_data_dir() (which tests isolate through TRA_DATA_DIR)."""
    from app.paths import user_data_dir

    assert installer_shutdown_marker_path() == (
        user_data_dir() / ".installer_shutdown"
    )


# ═════════════ 2. severity of the downgraded action ═════════════


def test_installer_restart_action_is_info_not_critical():
    """The whole point: no red badge, no incident, no alert fan-out."""
    from app.api.health import (
        _classify_audit_action,
        is_critical_audit_action,
    )

    assert not is_critical_audit_action("PROCESS_RESTART_BY_INSTALLER")
    assert _classify_audit_action("PROCESS_RESTART_BY_INSTALLER") == "info"


def test_genuine_crash_action_stays_critical():
    """The downgrade must not have weakened the real-crash signal."""
    from app.api.health import is_critical_audit_action

    assert is_critical_audit_action("PROCESS_RESTART_UNEXPECTED")


# ═════════════ 3. boot-probe decision table ═════════════


def _boot_verdict(prev, installer_stop: bool) -> str | None:
    """P.99 — the probe's decision now lives in the pure classifier
    `app/modules/ops/restart_probe.py`, which the lifespan calls. Exercise
    the real function instead of a mirror that could drift."""
    from app.modules.ops.restart_probe import classify_previous_shutdown

    clean = bool(prev.get("clean")) if isinstance(prev, dict) else False
    verdict = classify_previous_shutdown(
        clean=clean,
        first_ever=prev is None,
        installer_stop=installer_stop,
        os_session_end=False,
        last_alive_unix=None,
        boot_time_unix=None,
    )
    return verdict.action if verdict is not None else None


@pytest.mark.parametrize(
    "prev,installer_stop,expected,label",
    [
        (None, False, None, "first-ever boot — nothing to report"),
        (None, True, None, "first-ever boot — marker alone reports nothing"),
        ({"clean": True}, False, None, "clean shutdown"),
        (
            {"clean": True},
            True,
            None,
            "graceful quit succeeded — marker consumed silently",
        ),
        (
            {"clean": False},
            False,
            "PROCESS_RESTART_UNEXPECTED",
            "genuine crash — stays CRITICAL",
        ),
        (
            {"clean": False},
            True,
            "PROCESS_RESTART_BY_INSTALLER",
            "installer's taskkill fallback won — downgraded to INFO",
        ),
    ],
)
def test_boot_probe_decision(prev, installer_stop, expected, label):
    assert _boot_verdict(prev, installer_stop) == expected, label


# ═════════════ 4. structural pins on the shipped probe ═════════════


def test_lifespan_probe_wires_the_marker_downgrade():
    """The guard and the downgrade must both remain in the shipped
    probe (same pin style as test_p95_review_lock_and_boot.py)."""
    src = Path("app/lifespan.py").read_text(encoding="utf-8")
    # P.95 pins still intact:
    assert "first_ever = prev is None" in src
    assert "if not clean and not first_ever:" in src
    # P.97 — marker consumed on EVERY boot, downgrade recorded:
    assert "consume_installer_shutdown_marker" in src
    # P.99 — the probe hands the decision to the pure classifier, which owns
    # the action names.
    assert "classify_previous_shutdown(" in src
    probe = Path("app/modules/ops/restart_probe.py").read_text(encoding="utf-8")
    assert '"PROCESS_RESTART_BY_INSTALLER"' in probe
    assert '"PROCESS_RESTART_UNEXPECTED"' in probe


def test_installer_writes_marker_and_tries_graceful_shutdown_first():
    """The .iss side of the contract: marker filename + endpoint +
    confirm body, and the graceful attempt ordered before the kill."""
    iss = (
        Path(__file__).resolve().parents[3] / "installer" / "tra_trading.iss"
    ).read_text(encoding="utf-8")
    assert ".installer_shutdown" in iss
    assert "/api/control/shutdown" in iss
    assert '{"confirm":"QUIT"}' in iss
    assert iss.index("TryGracefulShutdown();") < iss.index(
        "KillOk := KillRunningProcess();"
    ), "graceful shutdown must be attempted BEFORE the taskkill fallback"
