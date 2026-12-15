"""P.103 round 22 (tests#0 / money-other#1 / claims#3) — S1 in the app.

Round 21's S1 (the drawdown throttle skips while soft_restart or a mode
switch rebuilds the engine) was tested only with throttles the tests built
themselves, and "a long run of skips shows on the heartbeat" only through
the string helper. The two pieces the app depends on were untested: the probe
the lifespan passes (reading app.state.soft_restart_in_progress and
mode_switch_in_progress) and the loop's SKIPPED_REBUILD branch (re-check in
15 s at most; the heartbeat error once a rebuild has run past 15 min).

The loop step is now a function (`rebuild_skip_step`), and the loop's boot
delay and interval take test overrides that can only shorten them. A real
keyless DEMO boot then shows the probe and the loop at work.

Every test fails on the round-21 code.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from tests.unit.test_p501_review20_loops import _keyless_app


def test_the_loop_step_rechecks_within_15_s_and_reports_a_long_rebuild():
    from app.modules.risk.drawdown_throttle import REBUILD_RECHECK_S, rebuild_skip_step

    assert REBUILD_RECHECK_S == 15.0
    now = 10_000.0
    fresh = SimpleNamespace(rebuild_skipped_since=now - 60)
    assert rebuild_skip_step(fresh, interval_s=300, now=now) == (15.0, None)
    held = SimpleNamespace(rebuild_skipped_since=now - 901)
    sleep, err = rebuild_skip_step(held, interval_s=300, now=now)
    assert sleep == 15.0
    assert err is not None and "engine rebuild" in err and "901s" in err
    # a shorter interval is kept (never lengthened to 15 s)
    assert rebuild_skip_step(fresh, interval_s=5, now=now)[0] == 5.0


def test_the_lifespan_loop_uses_the_step():
    import inspect

    import app.lifespan as lifespan_mod

    src = inspect.getsource(lifespan_mod)
    i = src.index('if getattr(_decision, "kind", None) == "SKIPPED_REBUILD":')
    assert "rebuild_skip_step(" in src[i:i + 900]


@pytest.mark.parametrize("raw,expected", [
    (None, 300.0), ("0.2", 0.2), ("100000", 300.0), ("-5", 0.1), ("junk", 300.0),
])
def test_the_loop_overrides_can_only_shorten_the_wait(raw, expected):
    from app.modules.risk.drawdown_throttle import loop_seconds_override

    assert loop_seconds_override(raw, default=300.0) == pytest.approx(expected)


@pytest.mark.timeout(180)
async def test_the_booted_throttle_skips_while_the_app_rebuilds_and_the_loop_says_so(
    monkeypatch, tmp_path, no_real_side_effects,
):
    """A keyless DEMO boot. The throttle the app built skips while
    app.state says a Restart or a mode switch is rebuilding; its loop
    re-checks quickly and, once the skip has been held past 15 min, its
    heartbeat carries the rebuild error. Cleared, it evaluates again."""
    from app.lifespan import lifespan as lifespan_cm

    monkeypatch.setenv("TRA_EQUITY_WRITER_BOOT_DELAY_S", "0")
    monkeypatch.setenv("TRA_DRAWDOWN_BOOT_DELAY_S", "0")
    monkeypatch.setenv("TRA_DRAWDOWN_INTERVAL_S", "0.2")
    app = await _keyless_app(monkeypatch, tmp_path, mode_env=None)
    async with lifespan_cm(app):
        thr = app.state.drawdown_throttle
        hb = app.state.heartbeat_repo
        app.state.soft_restart_in_progress = True
        first = (await thr.run_once()).kind
        app.state.soft_restart_in_progress = False
        app.state.mode_switch_in_progress = 1
        second = (await thr.run_once()).kind
        thr.rebuild_skipped_since = time.monotonic() - 1000
        err = ""
        for _ in range(100):
            row = (await hb._load()).get("drawdown_throttle_loop") or {}
            err = str(row.get("last_error") or "")
            if "engine rebuild" in err:
                break
            await asyncio.sleep(0.05)
        app.state.mode_switch_in_progress = 0
        third = (await thr.run_once()).kind
    assert first == "SKIPPED_REBUILD"
    assert second == "SKIPPED_REBUILD"
    assert "engine rebuild" in err and "has not evaluated" in err
    assert third != "SKIPPED_REBUILD"
