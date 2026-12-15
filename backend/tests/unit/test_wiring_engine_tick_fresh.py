"""P.95 A3 — the wiring check watches the loop that actually trades.

`heartbeat_repo.bump` has ~30 call sites and every one is in
`lifespan.py`: every AUXILIARY loop was monitored and the trading loop was
not. So the A1 LIVE-submit deadlock — which stops `_run_exit_management`,
i.e. the max-hold sweep and the 15:55 EOD flatten — was invisible to every
indicator the app has: tray green, `/api/health/summary` green, wiring
check green, engine dead.

One `WiringExpectation` closes that, and it is the highest-leverage reuse
available: `run_wiring_check` already audits red gaps as
`WIRING_GAP_CRITICAL`, which is already in `_CRITICAL_EXACT`, already fans
out to the alert sink and the incident ledger, and already runs at boot,
on both soft-restart branches, and on the 10-minute loop. Detection of
"the engine stopped trading" goes from NEVER to <=10 minutes.

`severity="live_red"` — amber in PAPER, RED in LIVE.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace


from app.modules.ops.wiring_check import build_registry, evaluate_wiring

_KEY = "engine_tick_fresh"


def _state(*, last_tick_at, running=True, mode="PAPER"):
    return SimpleNamespace(
        settings=SimpleNamespace(mode=mode),
        orchestrator=SimpleNamespace(
            running=running,
            last_tick_at=last_tick_at,
            tick_seconds=5.0,
        ),
    )


def _exp():
    reg = build_registry()
    match = [e for e in reg if e.key == _KEY]
    assert match, (
        f"no WiringExpectation keyed {_KEY!r} — the trading loop is still "
        "the one loop nothing monitors"
    )
    return match[0]


def test_the_expectation_exists_and_is_live_red():
    exp = _exp()
    assert exp.severity == "live_red"
    assert exp.effective_severity(_state(last_tick_at=None)) == "amber"
    assert (
        exp.effective_severity(_state(last_tick_at=None, mode="LIVE")) == "red"
    )


def test_no_gap_when_ticks_are_fresh():
    st = _state(last_tick_at=datetime.now(UTC))
    exp = _exp()
    assert exp.applies(st) is True
    assert exp.check(st) is True


def test_gap_when_the_last_tick_is_stale():
    """The failure this exists to catch: the loop stopped, silently."""
    st = _state(last_tick_at=datetime.now(UTC) - timedelta(minutes=30))
    exp = _exp()
    assert exp.applies(st) is True
    res = exp.check(st)
    assert res is not True, "a 30-minute-old tick must register as a gap"
    assert isinstance(res, str) and res, "the gap should say how stale it is"


def test_does_not_apply_when_the_engine_is_not_running():
    """A paused / stopped engine is not a stalled one — this must not
    false-alarm, or the operator learns to ignore it."""
    st = _state(last_tick_at=None, running=False)
    assert _exp().applies(st) is False


def test_does_not_apply_before_the_first_tick():
    """At boot there is no `last_tick_at` yet; that is not a gap."""
    st = _state(last_tick_at=None, running=True)
    exp = _exp()
    if exp.applies(st):
        assert exp.check(st) is True, "a never-ticked fresh boot is not a gap"


def test_a_stale_tick_surfaces_as_a_red_gap_in_live():
    """End to end through the real evaluator, in LIVE."""
    st = _state(
        last_tick_at=datetime.now(UTC) - timedelta(minutes=30), mode="LIVE"
    )
    rep = evaluate_wiring(st)
    keys = [g.get("key") for g in rep.gaps]
    assert _KEY in keys, f"stale tick not reported as a gap: {rep.gaps}"
    gap = next(g for g in rep.gaps if g.get("key") == _KEY)
    assert gap.get("severity") == "red", gap


def test_fresh_ticks_produce_no_gap_through_the_evaluator():
    st = _state(last_tick_at=datetime.now(UTC), mode="LIVE")
    rep = evaluate_wiring(st)
    assert _KEY not in [g.get("key") for g in rep.gaps]
