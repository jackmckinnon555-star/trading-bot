"""P.101 review 11 — sleeve holds for unusable saved values, and the shared Finnhub client.

- The relaunch / soft_restart rewire (`_rewire_sleeve_locks`) holds a
  strategy whose saved operator lock is not a usable number (NaN, negative,
  a bool, text) at 0: the real SleeveAllocator carries a 0.0 lock, the
  sizer's `_sleeve_risk_multiplier` reads 0, a SLEEVE_LOCK_UNUSABLE_ON_REWIRE
  audit row says so, and a usable reallocator cut for the same strategy does
  not override it (a lock wins). Review 10 skipped the value, which ran the
  strategy at its full design sleeve (or at the reallocator's cut).
- The weekly reallocation reads an unusable saved target in its own-cut map
  as 0, the value the rewire applies, so a slot the rewire held at 0 is
  recognised as the pass's OWN cut and re-derived (it was read as a foreign
  cut and stuck at 0 for good).
- LifecycleManager._operator_locks reads an unusable saved lock as 0 (a NaN
  lock was ignored by min() and a text one skipped, so a correlation cut's
  level sat above the operator's lock).
- MarketData.stop() no longer closes the injected, shared Finnhub client
  (a soft_restart stopped the boot MarketData and left every rebuilt holder
  on a closed client); lifespan shutdown closes it once, after the stop loop
  and before adaptive.persist().

Tests named `..._control` pass on the pre-round-11 code too; every other
test fails there and passes now.
"""
from __future__ import annotations

import math
import pathlib
from types import SimpleNamespace
from typing import Any

import pytest
from app.modules.market_data.aggregator import MarketData
from app.modules.strategies.orchestrator import _sleeve_risk_multiplier

from tests.unit.test_p501_review6_sleeves import (
    _WINNING,
    _Audit,
    _corr_rows,
    _levels,
    _mgr,
    _realloc_state,
    _Repo,
    _snapshot,
)

LOCKS = "sleeve_operator_locks"
RK = "sleeve_realloc_applied"
THROTTLE = "drawdown_throttle_state"
UNUSABLE_AUDIT = "SLEEVE_LOCK_UNUSABLE_ON_REWIRE"

# Read through a module constant so a probe can point it at another copy.
_LIFESPAN = pathlib.Path(__file__).resolve().parents[2] / "app" / "lifespan.py"

_BAD_LOCKS = [math.nan, -0.5, math.inf, True, "garbage"]
_BAD_TARGETS = [math.nan, -0.3, math.inf, True, "x", None]


async def _rewire(state) -> None:
    from app.api.settings import _rewire_sleeve_locks

    await _rewire_sleeve_locks(state, state.sleeve_allocator, state.orchestrator)


def _fresh_state(repo: _Repo):
    """A rebuilt allocator and fresh strategy instances at their design
    sleeve (no instance attribute: the class default 0.08), as a relaunch
    or soft_restart builds them."""
    st = _realloc_state(repo)
    for slot in st.orchestrator.slots.values():
        assert "sleeve_pct" not in vars(slot.strategy)
        assert slot.strategy.sleeve_pct == pytest.approx(0.08)
    return st


def _strat(st, sid: str = "STRAT_A"):
    return st.orchestrator.slots[sid].strategy


# ───────────────── 1. the rewire holds an unusable lock at 0 ─────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", _BAD_LOCKS)
async def test_an_unusable_saved_lock_pins_the_real_allocator_and_the_sizer_at_zero(bad):
    """review 11 — lock present at 0.0, the sizer multiplier 0, one audit row."""
    repo = _Repo({LOCKS: {"STRAT_A": bad}})
    st = _fresh_state(repo)
    await _rewire(st)

    alloc = st.sleeve_allocator
    assert alloc._operator_locks == {"STRAT_A": 0.0}
    assert alloc.get("STRAT_A") == 0.0
    a = _strat(st)
    assert a.sleeve_pct == 0.0
    assert _sleeve_risk_multiplier(a) == 0.0
    # The other strategy is untouched.
    assert _strat(st, "STRAT_B").sleeve_pct == pytest.approx(0.08)
    assert _sleeve_risk_multiplier(_strat(st, "STRAT_B")) == pytest.approx(1.0)

    rows = [c for c in st.audit_logger.calls if c.get("action") == UNUSABLE_AUDIT]
    assert len(rows) == 1
    assert rows[0]["user"] == "system"
    p = rows[0]["payload"]
    assert p["strategy_id"] == "STRAT_A"
    assert p["applied_pct"] == 0.0
    assert p["raw"] == repr(bad)[:40]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", _BAD_LOCKS)
async def test_a_usable_reallocator_cut_does_not_override_an_unusable_lock(bad):
    """review 11 — a lock wins: the saved 0.02 cut for the same strategy is not applied."""
    repo = _Repo({LOCKS: {"STRAT_A": bad}, RK: {"targets": {"STRAT_A": 0.02}}})
    st = _fresh_state(repo)
    await _rewire(st)

    a = _strat(st)
    assert a.sleeve_pct == 0.0
    assert _sleeve_risk_multiplier(a) == 0.0
    assert st.sleeve_allocator._operator_locks == {"STRAT_A": 0.0}
    assert len(st.audit_logger.payloads(UNUSABLE_AUDIT)) == 1


@pytest.mark.asyncio
async def test_a_usable_saved_lock_applies_as_before_and_writes_no_unusable_audit_control():
    """control — a usable lock (0.03) is re-applied, wins over a saved cut, and is not audited."""
    repo = _Repo({LOCKS: {"STRAT_A": 0.03}, RK: {"targets": {"STRAT_A": 0.02}}})
    st = _fresh_state(repo)
    await _rewire(st)

    a = _strat(st)
    assert st.sleeve_allocator._operator_locks == {"STRAT_A": pytest.approx(0.03)}
    assert a.sleeve_pct == pytest.approx(0.03)
    assert _sleeve_risk_multiplier(a) == pytest.approx(0.03 / 0.08)
    assert st.audit_logger.payloads(UNUSABLE_AUDIT) == []


@pytest.mark.asyncio
async def test_only_the_unusable_locks_of_a_mixed_store_are_held_and_audited():
    """review 11 — each unusable lock is held and audited once; a usable one beside it is not."""
    repo = _Repo({LOCKS: {"STRAT_A": math.nan, "STRAT_B": 0.03, "GHOST": "garbage"}})
    st = _fresh_state(repo)
    await _rewire(st)

    assert st.sleeve_allocator._operator_locks == {
        "STRAT_A": 0.0, "STRAT_B": pytest.approx(0.03), "GHOST": 0.0,
    }
    assert _strat(st).sleeve_pct == 0.0
    assert _strat(st, "STRAT_B").sleeve_pct == pytest.approx(0.03)
    audited = sorted(p["strategy_id"] for p in st.audit_logger.payloads(UNUSABLE_AUDIT))
    assert audited == ["GHOST", "STRAT_A"]
    assert all(p["applied_pct"] == 0.0 for p in st.audit_logger.payloads(UNUSABLE_AUDIT))


class _RaisingAudit(_Audit):
    async def record(self, **kw: Any) -> None:
        self.calls.append(kw)
        raise RuntimeError("audit database is locked")


@pytest.mark.asyncio
async def test_a_failing_audit_write_does_not_undo_the_hold():
    """review 11 — the audit is best-effort; the 0 hold stands without it."""
    repo = _Repo({LOCKS: {"STRAT_A": -0.5}})
    st = _fresh_state(repo)
    st.audit_logger = _RaisingAudit()
    await _rewire(st)

    assert [c["action"] for c in st.audit_logger.calls] == [UNUSABLE_AUDIT]
    assert st.sleeve_allocator._operator_locks == {"STRAT_A": 0.0}
    assert _strat(st).sleeve_pct == 0.0
    assert _sleeve_risk_multiplier(_strat(st)) == 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [math.nan, -0.5, True, "garbage"])
async def test_the_weekly_pass_keeps_a_strategy_held_by_an_unusable_lock_at_zero(bad):
    """review 11 — the allocator's 0.0 lock survives the next reallocation pass
    (review 10: no lock, the saved cut applied, and the pass re-derived it to design)."""
    from app.modules.strategies.sleeve_realloc import run_sleeve_reallocation

    repo = _Repo({LOCKS: {"STRAT_A": bad}, RK: {"targets": {"STRAT_A": 0.02}}})
    st = _fresh_state(repo)
    await _rewire(st)
    assert _strat(st).sleeve_pct == 0.0

    assert st.conviction_gate.last_pnls["STRAT_A"] == _WINNING
    await run_sleeve_reallocation(st)
    assert _strat(st).sleeve_pct == 0.0
    assert _sleeve_risk_multiplier(_strat(st)) == 0.0
    assert _strat(st, "STRAT_B").sleeve_pct == pytest.approx(0.08)
    # The loop's own prior cut is carried for the locked strategy, as before.
    assert repo.data[RK]["targets"] == {"STRAT_A": pytest.approx(0.02)}


# ──────────── 2. the weekly pass reads an unusable saved target as 0 ────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", _BAD_TARGETS)
async def test_the_weekly_pass_reads_an_unusable_saved_target_as_its_own_zero_cut(bad):
    """review 11 — a slot the rewire held at 0 is the pass's own cut and is re-derived."""
    from app.modules.strategies.sleeve_realloc import run_sleeve_reallocation

    repo = _Repo({RK: {"targets": {"STRAT_A": bad}}})
    st = _realloc_state(repo)
    a = _strat(st)
    a.sleeve_pct = 0.0  # where the relaunch rewire holds it for this saved value

    res = await run_sleeve_reallocation(st)
    assert res.get("status") != "skipped"
    # Equal evidence: the re-derived target is the full design sleeve.
    assert a.sleeve_pct == pytest.approx(0.08)
    assert _sleeve_risk_multiplier(a) == pytest.approx(1.0)
    # Back at design, so the map no longer lists it.
    assert repo.data[RK]["targets"] == {}
    rows = st.audit_logger.payloads("SLEEVE_REALLOCATED")
    assert len(rows) == 1
    [row] = [r for r in rows[0]["applied"] if r["strategy_id"] == "STRAT_A"]
    assert row["before_pct"] == 0.0
    assert row["after_pct"] == pytest.approx(0.08)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [math.nan, -0.3, True, "x"])
async def test_the_relaunch_hold_and_the_weekly_pass_agree_on_an_unusable_target(bad):
    """review 11 — the rewire holds the strategy at 0 until the pass rewrites
    the saved value; the pass then owns that 0 and re-derives it."""
    from app.modules.strategies.sleeve_realloc import run_sleeve_reallocation

    repo = _Repo({RK: {"targets": {"STRAT_A": bad}}})
    st = _fresh_state(repo)
    await _rewire(st)
    a = _strat(st)
    assert a.sleeve_pct == 0.0
    assert _sleeve_risk_multiplier(a) == 0.0
    # A saved cut is not an operator lock: nothing is pinned on the allocator.
    assert st.sleeve_allocator._operator_locks == {}

    await run_sleeve_reallocation(st)
    assert a.sleeve_pct == pytest.approx(0.08)
    assert repo.data[RK]["targets"] == {}


@pytest.mark.asyncio
async def test_a_foreign_zero_cut_with_no_saved_target_is_still_respected_control():
    """control — a slot at 0 that the map does not list is someone else's cut: never raised."""
    from app.modules.strategies.sleeve_realloc import run_sleeve_reallocation

    repo = _Repo({RK: {"targets": {}}})
    st = _realloc_state(repo)
    a = _strat(st)
    a.sleeve_pct = 0.0

    await run_sleeve_reallocation(st)
    assert a.sleeve_pct == 0.0
    assert repo.data[RK]["targets"] == {}


# ─────────────── 3. the lifecycle reads an unusable lock as 0 ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [math.nan, -1, math.inf, True, "x"])
async def test_lifecycle_operator_locks_read_an_unusable_value_as_zero(bad):
    """review 11 — NaN was ignored by min(), text skipped, a bool read as 1.0."""
    repo = _Repo({LOCKS: {"A": bad, "B": 0.03}})
    mgr = _mgr([], repo=repo, calls=[])
    got = await mgr._operator_locks()
    assert set(got) == {"A", "B"}
    assert got["A"] == 0.0
    assert got["B"] == pytest.approx(0.03)


@pytest.mark.asyncio
async def test_lifecycle_operator_locks_keep_usable_values_control():
    """control — usable numbers (a numeric string and 0 included) are kept as they are."""
    repo = _Repo({LOCKS: {"A": 0.03, "B": "0.05", "C": 0, "D": 1}})
    mgr = _mgr([], repo=repo, calls=[])
    got = await mgr._operator_locks()
    assert got == {
        "A": pytest.approx(0.03), "B": pytest.approx(0.05), "C": 0.0, "D": pytest.approx(1.0),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [math.nan, True, "x"])
async def test_a_mid_throttle_cut_on_an_unusable_lock_records_level_zero(bad):
    """review 11 — the cut's level comes from min(snapshot, lock) x 0.5 with the
    lock read as 0, so the throttle's recovery snapshot is capped at 0, not 0.1."""
    repo = _Repo({
        THROTTLE: {
            "mode": "PAPER", "active_level": "DRAWDOWN_THROTTLE_50PCT",
            "pre_throttle_sleeves": {"A": 0.2, "B": 0.2},
        },
        LOCKS: {"A": bad},
    })
    calls: list = []
    mgr = _mgr(_corr_rows(), repo=repo, calls=calls)
    mgr.orchestrator.slots["A"].strategy.sleeve_pct = 0.1
    mgr.orchestrator.slots["B"].strategy.sleeve_pct = 0.1
    await mgr._correlation_aware_cuts(sleeves={"A": 0.1, "B": 0.1}, decay_inputs=[])

    assert calls == [("A", pytest.approx(0.05))]
    rec = _levels(repo)["A"]
    assert rec["level"] == 0.0
    assert rec["on_lock"] == 0.0
    assert _snapshot(repo)["A"] == 0.0
    assert _snapshot(repo)["B"] == pytest.approx(0.2)


# ──────────── 4. MarketData.stop() leaves the shared Finnhub client open ────────────


class _Streams:
    def __init__(self) -> None:
        self.stopped = 0

    def on_bar(self, fn) -> None:  # MarketData.__init__ hook
        pass

    async def stop_streams(self) -> None:
        self.stopped += 1


class _Finnhub:
    """The shared client: usable until closed."""

    def __init__(self) -> None:
        self.closed = 0

    async def aclose(self) -> None:
        self.closed += 1

    async def quote(self, symbol: str) -> dict[str, float]:
        if self.closed:
            raise RuntimeError("client has been closed")
        return {"c": 1.0}


def _md(streams: _Streams, finnhub: _Finnhub | None) -> MarketData:
    return MarketData(
        alpaca=streams,  # type: ignore[arg-type]
        finnhub=finnhub,  # type: ignore[arg-type]
        yfinance=SimpleNamespace(),  # type: ignore[arg-type]
        flexis=SimpleNamespace(),  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_market_data_stop_stops_the_streams_and_leaves_the_injected_finnhub_open():
    """review 11 — a soft_restart stops the boot MarketData; the rebuilt one
    (and the event router, the orchestrator) keep the same working client."""
    fh = _Finnhub()
    boot_streams, rebuilt_streams = _Streams(), _Streams()
    boot = _md(boot_streams, fh)
    rebuilt = _md(rebuilt_streams, fh)

    await boot.stop()
    assert boot_streams.stopped == 1
    assert fh.closed == 0
    assert rebuilt.finnhub is fh
    assert await rebuilt.finnhub.quote("AAPL") == {"c": 1.0}

    await rebuilt.stop()
    assert rebuilt_streams.stopped == 1
    assert fh.closed == 0


@pytest.mark.asyncio
async def test_market_data_stop_without_finnhub_stops_the_streams_control():
    """control — no Finnhub client: stop() still stops the alpaca streams."""
    streams = _Streams()
    await _md(streams, None).stop()
    assert streams.stopped == 1


# ──────────── 5. lifespan shutdown closes the Finnhub client once ────────────


def test_shutdown_closes_the_shared_finnhub_client_after_the_stop_loop():
    """review 11 — closed once, after the orchestrator / reconciler / market_data
    stop loop (outside it) and before adaptive.persist(), and a failed close is
    only logged."""
    src = _LIFESPAN.read_text(encoding="utf-8")
    start = src.index('("orchestrator", orchestrator),')
    end = src.index("adaptive.persist()", start)
    block = src[start:end]
    for name in ('("reconciler", reconciler)', '("market_data", market_data)'):
        assert name in block

    stop_at = block.index("await _obj.stop()")
    fh_at = block.index('getattr(app.state, "finnhub", None)')
    close_at = block.index("await _fh.aclose()")
    assert stop_at < fh_at < close_at
    assert "shutdown.finnhub_err" in block[close_at:]
    assert block.count(".aclose()") == 1

    # Outside the loop: the `_fh =` line sits at the `for _name, _boot` indent.
    loop_at = src.rindex("for _name, _boot in (", 0, start)
    lines = src[src.rindex("\n", 0, loop_at) + 1:end].splitlines()
    for_line = lines[0]
    assert for_line.lstrip().startswith("for _name, _boot in (")
    [fh_line] = [ln for ln in lines if 'getattr(app.state, "finnhub", None)' in ln]
    indent = len(for_line) - len(for_line.lstrip())
    assert len(fh_line) - len(fh_line.lstrip()) == indent
