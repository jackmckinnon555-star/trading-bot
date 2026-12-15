"""P.99 INC-4 — an orderly Windows shutdown is not a crash.

Every PROCESS_RESTART_UNEXPECTED on the operator's machine before p50.0 was
misleading: 4 orderly Windows shutdowns or restarts, 3 power losses or host
crashes, 1 older installer run. The app now notices WM_ENDSESSION (a hidden
window in app/win_session.py), leaves a pid-stamped marker, and the next boot
records the WARN-class PROCESS_RESTART_AFTER_OS_SESSION_END. No window is ever
created in these tests.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from app import paths
from app.modules.ops import restart_probe as rp
from app.win_session import (
    ENDSESSION_CLOSEAPP,
    ENDSESSION_CRITICAL,
    ENDSESSION_LOGOFF,
    describe_flags,
    handle_end_session,
    start_session_watcher,
)

# ═════════════ 1. the marker ═════════════


def test_marker_round_trip_for_the_same_pid():
    paths.write_os_session_end_marker(
        pid=4242, lparam_flags=0, at="2026-09-08T22:14:00+00:00"
    )
    rec = paths.consume_os_session_end_marker(4242)
    assert rec == {"pid": 4242, "at": "2026-09-08T22:14:00+00:00", "lparam_flags": 0}
    assert not paths.os_session_end_marker_path().exists()


def test_marker_from_another_run_is_deleted_but_not_honoured():
    paths.write_os_session_end_marker(pid=1111, lparam_flags=0, at="x")
    assert paths.consume_os_session_end_marker(2222) is None
    assert not paths.os_session_end_marker_path().exists()


def test_an_old_marker_is_still_honoured():
    """A machine can stay switched off for days after an orderly shutdown."""
    paths.write_os_session_end_marker(pid=5, lparam_flags=0, at="x")
    p = paths.os_session_end_marker_path()
    four_days_ago = time.time() - 4 * 86400
    os.utime(p, (four_days_ago, four_days_ago))
    assert paths.consume_os_session_end_marker(5) is not None


def test_marker_is_consumed_even_when_the_previous_pid_is_unknown():
    paths.write_os_session_end_marker(pid=5, lparam_flags=0, at="x")
    assert paths.consume_os_session_end_marker(None) is None
    assert not paths.os_session_end_marker_path().exists()


def test_absent_and_malformed_markers():
    assert paths.consume_os_session_end_marker(5) is None
    paths.os_session_end_marker_path().write_text("{not json", encoding="utf-8")
    assert paths.consume_os_session_end_marker(5) is None
    assert not paths.os_session_end_marker_path().exists()


def test_marker_lives_in_the_user_data_dir():
    assert paths.os_session_end_marker_path() == paths.user_data_dir() / ".os_session_end"


def test_marker_is_written_whole():
    paths.write_os_session_end_marker(pid=9, lparam_flags=ENDSESSION_LOGOFF, at="t")
    body = json.loads(paths.os_session_end_marker_path().read_text(encoding="utf-8"))
    assert body == {"pid": 9, "at": "t", "lparam_flags": ENDSESSION_LOGOFF}
    assert not paths.os_session_end_marker_path().with_name(".os_session_end.tmp").exists()


# ═════════════ 2. the WM_ENDSESSION handler ═════════════


def test_a_cancelled_end_of_session_does_nothing():
    calls: list = []
    ev = threading.Event()
    assert (
        handle_end_session(
            0, 0,
            write_marker=lambda **k: calls.append(k),
            request_shutdown=lambda: calls.append("shutdown") or True,
            teardown_done=ev,
            wait_s=0.0,
        )
        is False
    )
    assert calls == []


def test_an_ending_session_writes_the_marker_then_shuts_down_and_waits():
    written: list[dict] = []
    order: list[str] = []
    ev = threading.Event()

    def _write(**k):
        order.append("marker")
        written.append(k)

    def _shutdown():
        order.append("shutdown")
        ev.set()  # the teardown finishes promptly
        return True

    t0 = time.monotonic()
    assert handle_end_session(
        1, ENDSESSION_LOGOFF,
        write_marker=_write, request_shutdown=_shutdown,
        teardown_done=ev, pid=77, wait_s=5.0,
    ) is True
    assert time.monotonic() - t0 < 2.0  # returned once the teardown finished
    assert order == ["marker", "shutdown"]
    assert written[0]["pid"] == 77
    assert written[0]["lparam_flags"] == ENDSESSION_LOGOFF


def test_the_wait_is_bounded_when_the_teardown_never_finishes():
    t0 = time.monotonic()
    handle_end_session(
        1, 0,
        write_marker=lambda **k: None, request_shutdown=lambda: True,
        teardown_done=threading.Event(), wait_s=0.05,
    )
    assert time.monotonic() - t0 < 2.0


def test_a_failed_marker_write_still_requests_the_shutdown():
    requested: list[bool] = []

    def _boom(**k):
        raise OSError("disk full")

    assert handle_end_session(
        1, 0,
        write_marker=_boom,
        request_shutdown=lambda: requested.append(True) or True,
        teardown_done=threading.Event(), wait_s=0.0,
    ) is False
    assert requested == [True]


def test_describe_flags():
    assert describe_flags(0) == "shutdown or restart"
    assert "sign-out" in describe_flags(ENDSESSION_LOGOFF)
    assert "update" in describe_flags(ENDSESSION_CLOSEAPP)
    assert "forced" in describe_flags(ENDSESSION_CRITICAL)


def test_the_watcher_never_starts_inside_pytest():
    assert start_session_watcher() is None


# ═════════════ 3. the boot classification ═════════════


@pytest.mark.parametrize(
    "kw,expected",
    [
        (dict(clean=True), None),
        (dict(first_ever=True), None),
        (dict(installer_stop=True), (rp.ACTION_BY_INSTALLER, "INFO")),
        (dict(installer_stop=True, os_session_end=True), (rp.ACTION_BY_INSTALLER, "INFO")),
        (dict(os_session_end=True), (rp.ACTION_AFTER_OS_SESSION_END, "WARN")),
        (
            dict(last_alive_unix=1000.0, boot_time_unix=2000.0),
            (rp.ACTION_UNEXPECTED, "CRITICAL", rp.CAUSE_PC_RESTARTED),
        ),
        (
            dict(last_alive_unix=3000.0, boot_time_unix=2000.0),
            (rp.ACTION_UNEXPECTED, "CRITICAL", rp.CAUSE_APP_DIED),
        ),
        (dict(), (rp.ACTION_UNEXPECTED, "CRITICAL", rp.CAUSE_UNKNOWN)),
    ],
)
def test_classification_table(kw, expected):
    args = dict(
        clean=False, first_ever=False, installer_stop=False, os_session_end=False,
        last_alive_unix=None, boot_time_unix=None,
    )
    args.update(kw)
    verdict = rp.classify_previous_shutdown(**args)
    if expected is None:
        assert verdict is None
        return
    assert (verdict.action, verdict.severity) == expected[:2]
    if len(expected) == 3:
        assert verdict.cause == expected[2]


def test_a_windows_shutdown_is_a_warning_and_a_crash_stays_critical():
    from app.api.health import _classify_audit_action, is_critical_audit_action

    assert _classify_audit_action(rp.ACTION_AFTER_OS_SESSION_END) == "warning"
    assert not is_critical_audit_action(rp.ACTION_AFTER_OS_SESSION_END)
    assert is_critical_audit_action(rp.ACTION_UNEXPECTED)


def test_notes_name_the_cause_and_do_not_claim_a_keep_alive_task():
    power = rp.classify_previous_shutdown(
        clean=False, first_ever=False, installer_stop=False, os_session_end=False,
        last_alive_unix=1.0, boot_time_unix=2.0,
    )
    died = rp.classify_previous_shutdown(
        clean=False, first_ever=False, installer_stop=False, os_session_end=False,
        last_alive_unix=3.0, boot_time_unix=2.0,
    )
    assert "power loss" in power.note
    assert "crashed or was killed" in died.note
    for v in (power, died):
        assert "keep-alive task if one is installed" in v.note
        assert "relaunches within ~2h" not in v.note


def test_last_alive_comes_from_the_newest_heartbeat():
    raw = {
        "audit_cache_loop": {"last_heartbeat_unix": 500.0},
        "strategy_tick": {"last_heartbeat_unix": 420.0},
        "broken": {"last_heartbeat_unix": "nope"},
        "zero": {"last_heartbeat_unix": 0},
        "not_a_dict": 7,
    }
    assert rp.last_alive_from_heartbeats(raw) == (500.0, 420.0)
    assert rp.last_alive_from_heartbeats(None) == (None, None)


def test_strategy_tick_comes_from_its_own_key():
    assert rp.strategy_tick_from_state({"unix": 1234.5, "at": "x"}) == 1234.5
    assert rp.strategy_tick_from_state({"unix": "nope"}) is None
    assert rp.strategy_tick_from_state({"unix": 0}) is None
    assert rp.strategy_tick_from_state({}) is None
    assert rp.strategy_tick_from_state(None) is None


def test_iso_or_none():
    assert rp.iso_or_none(None) is None
    assert rp.iso_or_none(0.0).startswith("1970-01-01")


# ═════════════ 4. structural pins on the shipped wiring ═════════════


def test_lifespan_probe_uses_the_session_marker_and_the_classifier():
    src = Path("app/lifespan.py").read_text(encoding="utf-8")
    assert "consume_os_session_end_marker(prev_pid)" in src
    assert "classify_previous_shutdown(" in src
    assert '"pid": os.getpid()' in src
    assert "teardown_done.set()" in src
    # The strategy loop's last trading tick: written by the audit-cache loop,
    # read back by the next boot's probe.
    assert '"strategy_last_tick",' in src
    assert 'engine_state_repo.get("strategy_last_tick")' in src
    # A fresh run clears the teardown event before it marks itself unclean.
    assert src.index("_teardown_done.clear()") < src.index('"pid": os.getpid()')


def test_cli_starts_the_watcher_after_registering_the_shutdown_handler():
    src = Path("cli.py").read_text(encoding="utf-8")
    assert src.index("register_shutdown_handler(") < src.index(
        "start_session_watcher()"
    )
