"""P.104 — a duplicate launch must never be reported as a crash.

On 2026-09-22 20:55 the operator's instance recorded a CRITICAL
`PROCESS_RESTART_UNEXPECTED` with `outage_s: 1` while the previous run was
demonstrably still alive and trading. Two independent defects produced it:

1. `cli._find_free_port` bound a probe socket and CLOSED it again, but
   uvicorn with `lifespan="on"` does not bind until the whole lifespan
   startup has run (~14 s). For that window port 8765 was free, so a second
   launch passed the single-instance guard and booted a duplicate engine.
2. `classify_previous_shutdown` read the live instance's
   `clean_shutdown={"clean": False}` — the normal state of a run that has
   not stopped — and called it a crash, with no liveness check on the pid.

These tests pin both halves.
"""
from __future__ import annotations

import os
import socket

import cli
from app.modules.ops import restart_probe as rp


# ───────────────────────── 1. the port is HELD ─────────────────────────


def test_acquire_port_holds_the_port_so_a_second_caller_fails():
    """The guard must own the port from the instant it passes — not merely
    observe that it was free a moment ago."""
    port, sock = cli._acquire_port(0)  # 0 → OS picks a free port
    assert sock is not None
    try:
        real_port = sock.getsockname()[1]
        # A second acquire of the SAME port must fail while we hold it.
        again_port, again_sock = cli._acquire_port(real_port)
        assert again_sock is None, "port was not actually held"
        assert again_port == 0
    finally:
        sock.close()


def test_acquire_port_returns_a_listening_socket():
    """uvicorn is handed this socket directly, so it must already be
    listening — an un-listened socket would refuse connections."""
    _port, sock = cli._acquire_port(0)
    assert sock is not None
    try:
        # SO_ACCEPTCONN is non-zero only on a listening socket.
        assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) != 0
    finally:
        sock.close()


def test_acquire_port_released_after_close_is_reusable():
    """Sanity: holding is scoped to the socket's life, so a clean shutdown
    frees 8765 for the next launch."""
    port, sock = cli._acquire_port(0)
    real_port = sock.getsockname()[1]
    sock.close()
    again_port, again_sock = cli._acquire_port(real_port)
    try:
        assert again_sock is not None
        assert again_port == real_port
    finally:
        if again_sock is not None:
            again_sock.close()


# ──────────────── 2. a live predecessor is not a crash ────────────────


def _verdict(**kw):
    base = dict(
        clean=False,
        first_ever=False,
        installer_stop=False,
        os_session_end=False,
        last_alive_unix=1_790_000_000.0,
        boot_time_unix=1_789_000_000.0,  # PC did NOT restart
    )
    base.update(kw)
    return rp.classify_previous_shutdown(**base)


def test_live_predecessor_is_a_duplicate_launch_not_a_crash():
    v = _verdict(previous_alive=True)
    assert v is not None
    assert v.action == rp.ACTION_DUPLICATE_LAUNCH
    assert v.severity == "WARN"  # never CRITICAL
    assert v.cause == rp.CAUSE_PREVIOUS_STILL_ALIVE
    assert "still alive" in v.note.lower()


def test_dead_predecessor_still_reports_a_real_crash():
    """The regression guard: the new check must only DOWNGRADE a false
    positive, never hide a genuine crash."""
    v = _verdict(previous_alive=False)
    assert v is not None
    assert v.action == rp.ACTION_UNEXPECTED
    assert v.severity == "CRITICAL"
    assert v.cause == rp.CAUSE_APP_DIED


def test_duplicate_check_runs_before_the_pc_restart_cause():
    """A live predecessor wins even when the boot clock would otherwise say
    the PC restarted — the process cannot be both alive and gone."""
    v = _verdict(previous_alive=True, boot_time_unix=1_790_500_000.0)
    assert v.action == rp.ACTION_DUPLICATE_LAUNCH


def test_installer_and_session_end_are_unchanged():
    """P.99's verdicts must be untouched by the new branch."""
    assert _verdict(installer_stop=True).action == rp.ACTION_BY_INSTALLER
    assert (
        _verdict(os_session_end=True).action == rp.ACTION_AFTER_OS_SESSION_END
    )
    assert _verdict(clean=True) is None
    assert _verdict(first_ever=True) is None


# ─────────────── 3. the liveness probe itself is careful ───────────────


def test_previous_process_alive_never_matches_this_process():
    """A boot must not mistake ITSELF for its predecessor."""
    assert rp.previous_process_alive(os.getpid()) is False


def test_previous_process_alive_is_false_for_garbage():
    for bad in (None, "", "abc", 0, -1, [], {}):
        assert rp.previous_process_alive(bad) is False


def test_previous_process_alive_is_false_for_a_dead_pid():
    """An almost-certainly-unused pid must not read as alive. If the pid
    happens to exist it will be some other executable, which the name check
    rejects — either way the answer is False."""
    assert rp.previous_process_alive(2**22 - 1) is False


# ──────────────── 4. the wake lock (P.104 sleep prevention) ────────────────


def test_keep_awake_policy_only_during_a_live_session():
    """Awake only while a live engine AND the market is open — an idle app
    outside RTH must let the machine sleep, which is what the operator
    wants (the PC being off is normal operation)."""
    from app import power

    assert power.should_keep_awake(engine_up=True, in_rth=True) is True
    assert power.should_keep_awake(engine_up=True, in_rth=False) is False
    assert power.should_keep_awake(engine_up=False, in_rth=True) is False
    assert power.should_keep_awake(engine_up=False, in_rth=False) is False


def test_keep_awake_is_a_documented_noop_off_windows(monkeypatch):
    """Non-Windows returns None (unsupported), never False (failed)."""
    from app import power

    monkeypatch.setattr(power, "_IS_WINDOWS", False)
    assert power.set_keep_awake(True) is None
    assert power.supported() is False


def test_keep_awake_tracks_held_state_and_releases(monkeypatch):
    """`is_held` must reflect reality so the health surface cannot claim a
    lock it does not have."""
    from app import power

    applied: list[int] = []
    monkeypatch.setattr(power, "_IS_WINDOWS", True)
    monkeypatch.setattr(power, "_held", None, raising=False)
    monkeypatch.setattr(
        power, "_apply", lambda flags: applied.append(flags) or True
    )

    assert power.set_keep_awake(True) is True
    assert power.is_held() is True
    assert applied[-1] == power.ES_CONTINUOUS | power.ES_SYSTEM_REQUIRED

    power.release()
    assert power.is_held() is False
    assert applied[-1] == power.ES_CONTINUOUS  # system-required dropped


def test_keep_awake_reports_failure_rather_than_pretending(monkeypatch):
    """A refused wake lock must return False so the loop can put it on the
    heartbeat as last_error — the whole point of P.104 Part D."""
    from app import power

    monkeypatch.setattr(power, "_IS_WINDOWS", True)
    monkeypatch.setattr(power, "_held", None, raising=False)
    monkeypatch.setattr(power, "_apply", lambda flags: False)

    assert power.set_keep_awake(True) is False
    assert power.is_held() is False


def test_keep_awake_never_sets_display_required(monkeypatch):
    """We keep the SYSTEM awake, not the monitor — pinning a display lit all
    session is not this app's business."""
    from app import power

    ES_DISPLAY_REQUIRED = 0x00000002
    seen: list[int] = []
    monkeypatch.setattr(power, "_IS_WINDOWS", True)
    monkeypatch.setattr(power, "_held", None, raising=False)
    monkeypatch.setattr(power, "_apply", lambda flags: seen.append(flags) or True)

    power.set_keep_awake(True)
    assert all(not (f & ES_DISPLAY_REQUIRED) for f in seen)
