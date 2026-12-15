"""P.98 review round 2 — [C8] a slot that CANNOT trade the primary book must
neither RECEIVE nor PERTURB primary capital allocation.

ORB_SIP (P.98 E) is registered in the primary orchestrator DISABLED with the
structural reason BASELINE_ONLY_PROBE, and is KEPT by the baseline runner, so
the conviction gate stashes its $10k VALIDATION-BOOK series in `last_pnls`
(source "combined", n_primary=0). `run_sleeve_reallocation` built its roster
from every scored slot with no structural-disable check, so that virtual record
entered the allocator AND the `equal_share` mean — and moved the REAL book's
sleeves (which `_sleeve_risk_multiplier` multiplies into risk_pct) in both
directions.

The finding's probe (reproduced exactly below): roster ORB_BREAKOUT/PAIRS/
RSI2/IBS with 40 primary closes each leaves IBS at its 0.10 design sleeve;
adding ORB_SIP with 40 strong validation-book closes cut IBS to 0.030843 (-69%)
and loosened PAIRS 0.03 -> 0.0375 and RSI2 0.02 -> 0.025 (+25% each).

Pins:
  * the control pass reproduces the finding's numbers (fixture is honest);
  * a structurally-disabled slot (slot reason BASELINE_ONLY_PROBE /
    OPTIONS_ROUTING_UNAVAILABLE / REQUIRES_SHORTING_LIVE_LONG_ONLY, or the
    strategy's own `baseline_only` / `requires_options_routing` declaration)
    leaves every primary sleeve, `equal_share` and the persisted map exactly
    as the control pass — strong OR weak validation evidence;
  * the excluded slot itself is never written, and is reported as skipped;
  * an operator lock on an excluded slot neither deducts from the budget nor
    is rewritten by the loop;
  * a NON-structural disable (operator/manual) still participates — the fix
    is scoped to strategies that structurally cannot trade the primary book;
  * a prior own cut on a slot excluded by a permanent DECLARATION (ORB_SIP's
    `baseline_only`) is dropped from the persisted map (so a boot rewire never
    re-applies a validation-book-derived cut);
  * review round 3 — a prior own cut on a slot excluded only by the LIVE
    long-only POSTURE (PAIRS in LIVE) is carried in the persisted map (the cut
    was derived while it could trade; dropping it would up-size PAIRS for up
    to a week after a LIVE -> PAPER switch), and the slot is still untouched.
"""
from __future__ import annotations

import random
from types import SimpleNamespace
from typing import Any

import pytest
from app.modules.strategies.orchestrator import (
    BASELINE_ONLY_PROBE,
    OPTIONS_ROUTING_UNAVAILABLE,
    REQUIRES_SHORTING_LIVE_LONG_ONLY,
)
from app.modules.strategies.sleeve_allocator import SleeveAllocator
from app.modules.strategies.sleeve_realloc import run_sleeve_reallocation

# The finding's probe design sleeves (class attrs = DESIGN).
_PRIMARY_DESIGN = {
    "ORB_BREAKOUT": 0.15,
    "PAIRS_STAT_ARB": 0.15,
    "RSI2_REVERSION": 0.10,
    "IBS_REVERSION": 0.10,
}
_SIP_DESIGN = 0.15
_PRIMARY_SEEDS = {
    "ORB_BREAKOUT": (6.0, 1),
    "PAIRS_STAT_ARB": (5.0, 2),
    "RSI2_REVERSION": (4.0, 3),
    "IBS_REVERSION": (4.0, 4),
}

# The finding's control numbers (no ORB_SIP in the roster) …
_CONTROL = {
    "ORB_BREAKOUT": 0.15,
    "PAIRS_STAT_ARB": 0.03,
    "RSI2_REVERSION": 0.02,
    "IBS_REVERSION": 0.10,
}
# … and the perturbed numbers the bug produced with ORB_SIP in the roster.
_BUGGY = {
    "PAIRS_STAT_ARB": 0.0375,
    "RSI2_REVERSION": 0.025,
    "IBS_REVERSION": 0.030843,
}


def _series(mean: float, seed: int, n: int = 40) -> list[float]:
    rnd = random.Random(seed)
    return [rnd.gauss(mean, 40.0) for _ in range(n)]


_SIP_STRONG = _series(60.0, 5)
_SIP_WEAK = _series(-60.0, 5)


def _strat(sid: str, design: float, **flags: Any) -> Any:
    cls = type(f"S_{sid}", (), {"sleeve_pct": design, **flags})
    obj = cls()
    obj.id = sid
    return obj


class _RecordingAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def record(self, **kw: Any) -> None:
        self.calls.append(kw)


class _FakeEngineState:
    def __init__(self, data: dict | None = None) -> None:
        self.data: dict[str, Any] = dict(data or {})

    async def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    async def set(self, key: str, value: Any) -> None:
        self.data[key] = value


def _registry_shaped_sip() -> SimpleNamespace:
    """ORB_SIP exactly as `register_all_strategies` leaves it."""
    return SimpleNamespace(
        strategy=_strat("ORB_SIP", _SIP_DESIGN, baseline_only=True),
        enabled=False,
        disabled_reason=BASELINE_ONLY_PROBE,
    )


def _state(
    *,
    extra_slot: SimpleNamespace | None = None,
    extra_pnls: list[float] | None = None,
    es: _FakeEngineState | None = None,
) -> SimpleNamespace:
    slots: dict[str, Any] = {
        sid: SimpleNamespace(
            strategy=_strat(sid, design), enabled=True, disabled_reason=None
        )
        for sid, design in _PRIMARY_DESIGN.items()
    }
    pnls = {sid: _series(m, seed) for sid, (m, seed) in _PRIMARY_SEEDS.items()}
    snap: dict[str, dict] = {
        sid: {"source": "primary", "n_primary": 40} for sid in _PRIMARY_DESIGN
    }
    if extra_slot is not None:
        sid = extra_slot.strategy.id
        slots[sid] = extra_slot
        pnls[sid] = list(extra_pnls or [])
        # The conviction gate's stamp for a validation-book-only record.
        snap[sid] = {"source": "combined", "n_primary": 0}
    return SimpleNamespace(
        orchestrator=SimpleNamespace(slots=slots, _cached_equity=100_000.0),
        sleeve_allocator=SleeveAllocator(),
        conviction_gate=SimpleNamespace(last_pnls=pnls, snapshot=snap),
        audit_logger=_RecordingAudit(),
        engine_state_repo=es if es is not None else _FakeEngineState(),
        drawdown_throttle=None,
    )


def _primary_sleeves(st: SimpleNamespace) -> dict[str, float]:
    return {
        sid: float(st.orchestrator.slots[sid].strategy.sleeve_pct)
        for sid in _PRIMARY_DESIGN
    }


async def _control() -> tuple[SimpleNamespace, dict[str, Any]]:
    st = _state()
    res = await run_sleeve_reallocation(st)
    return st, res


@pytest.mark.asyncio
async def test_control_pass_reproduces_the_finding_numbers():
    st, res = await _control()
    assert res["status"] == "ok"
    assert _primary_sleeves(st) == pytest.approx(_CONTROL, abs=1e-9)
    assert res["equal_share"] == pytest.approx(0.25, abs=1e-9)


@pytest.mark.asyncio
@pytest.mark.parametrize("sip_pnls", [_SIP_STRONG, _SIP_WEAK], ids=["strong", "weak"])
async def test_baseline_only_probe_does_not_move_primary_sleeves(sip_pnls):
    ctl_st, ctl = await _control()
    sip = _registry_shaped_sip()
    st = _state(extra_slot=sip, extra_pnls=sip_pnls)

    res = await run_sleeve_reallocation(st)

    assert res["status"] == "ok"
    got = _primary_sleeves(st)
    # Identical to the roster WITHOUT ORB_SIP — no cut, no loosening.
    assert got == pytest.approx(_primary_sleeves(ctl_st), abs=1e-12)
    assert got == pytest.approx(_CONTROL, abs=1e-9)
    for sid, bad in _BUGGY.items():
        assert got[sid] != pytest.approx(bad, abs=1e-9), sid
    assert res["equal_share"] == pytest.approx(ctl["equal_share"], abs=1e-12)
    assert res["n_evaluated"] == ctl["n_evaluated"] == 4
    # Same persisted own-cut map as the control pass.
    assert (
        st.engine_state_repo.data["sleeve_realloc_applied"]["targets"]
        == ctl_st.engine_state_repo.data["sleeve_realloc_applied"]["targets"]
    )
    assert "ORB_SIP" not in st.engine_state_repo.data["sleeve_realloc_applied"]["targets"]
    # ORB_SIP itself neither receives nor is cut: untouched at design.
    assert sip.strategy.sleeve_pct == _SIP_DESIGN
    assert all(c["strategy_id"] != "ORB_SIP" for c in res["applied"])
    sip_skips = [s for s in res["skipped"] if s["strategy_id"] == "ORB_SIP"]
    assert len(sip_skips) == 1
    assert BASELINE_ONLY_PROBE in sip_skips[0]["reason"]
    # The audit row agrees (one light check: ORB_SIP not in applied).
    for call in st.audit_logger.calls:
        assert all(
            c["strategy_id"] != "ORB_SIP" for c in call["payload"]["applied"]
        )


def _slot_reason(reason: str) -> SimpleNamespace:
    return SimpleNamespace(
        strategy=_strat("STRUCT_X", _SIP_DESIGN), enabled=False, disabled_reason=reason
    )


def _duck_slot(**flags: Any) -> SimpleNamespace:
    # Older duck-typed slot doubles carry no enabled / disabled_reason attrs.
    return SimpleNamespace(strategy=_strat("STRUCT_X", _SIP_DESIGN, **flags))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make_slot",
    [
        lambda: _slot_reason(BASELINE_ONLY_PROBE),
        lambda: _slot_reason(OPTIONS_ROUTING_UNAVAILABLE),
        lambda: _slot_reason(REQUIRES_SHORTING_LIVE_LONG_ONLY),
        lambda: _duck_slot(baseline_only=True),
        lambda: _duck_slot(requires_options_routing=True),
    ],
    ids=[
        "slot_reason_baseline_only_probe",
        "slot_reason_options_routing_unavailable",
        "slot_reason_live_long_only",
        "strategy_flag_baseline_only",
        "strategy_flag_requires_options_routing",
    ],
)
async def test_every_structural_disable_is_excluded_from_allocation(make_slot):
    ctl_st, ctl = await _control()
    slot = make_slot()
    st = _state(extra_slot=slot, extra_pnls=_SIP_STRONG)

    res = await run_sleeve_reallocation(st)

    assert _primary_sleeves(st) == pytest.approx(_primary_sleeves(ctl_st), abs=1e-12)
    assert res["equal_share"] == pytest.approx(ctl["equal_share"], abs=1e-12)
    assert slot.strategy.sleeve_pct == _SIP_DESIGN
    assert any(s["strategy_id"] == "STRUCT_X" for s in res["skipped"])


@pytest.mark.asyncio
async def test_operator_lock_on_excluded_slot_neither_deducts_nor_is_rewritten():
    ctl_st, ctl = await _control()
    sip = _registry_shaped_sip()
    sip.strategy.sleeve_pct = 0.02  # the lock endpoint's write-through
    st = _state(extra_slot=sip, extra_pnls=_SIP_STRONG)
    st.sleeve_allocator.lock("ORB_SIP", 0.02)

    res = await run_sleeve_reallocation(st)

    assert _primary_sleeves(st) == pytest.approx(_primary_sleeves(ctl_st), abs=1e-12)
    assert res["equal_share"] == pytest.approx(ctl["equal_share"], abs=1e-12)
    assert sip.strategy.sleeve_pct == 0.02
    assert all(c["strategy_id"] != "ORB_SIP" for c in res["applied"])


@pytest.mark.asyncio
async def test_non_structural_disable_still_participates():
    """Scope guard: an operator/manual disable is a judgment, not a platform
    fact — the strategy can be re-enabled at any time, so its evidence stays
    in the roster exactly as before this fix."""
    manual = SimpleNamespace(
        strategy=_strat("MANUAL_OFF", _SIP_DESIGN), enabled=False, disabled_reason="manual"
    )
    st = _state(extra_slot=manual, extra_pnls=_SIP_STRONG)

    res = await run_sleeve_reallocation(st)

    assert res["n_evaluated"] == 5
    assert not any(s["strategy_id"] == "MANUAL_OFF" for s in res["skipped"])


@pytest.mark.asyncio
async def test_prior_own_cut_on_excluded_slot_is_dropped_and_slot_untouched():
    """A cut the loop wrote on ORB_SIP before this fix was derived from a
    validation-book record; it must not be re-applied by a boot rewire (the
    only path that lifts a structural disable builds a fresh instance), and
    the loop must not write the disabled slot either way."""
    es = _FakeEngineState(
        {"sleeve_realloc_applied": {"targets": {"ORB_SIP": 0.039474}}}
    )
    sip = _registry_shaped_sip()
    sip.strategy.sleeve_pct = 0.039474
    st = _state(extra_slot=sip, extra_pnls=_SIP_STRONG, es=es)

    await run_sleeve_reallocation(st)

    assert sip.strategy.sleeve_pct == 0.039474
    assert "ORB_SIP" not in es.data["sleeve_realloc_applied"]["targets"]


@pytest.mark.asyncio
async def test_prior_own_cut_on_live_long_only_exclusion_is_carried_and_slot_untouched():
    """Review round 3 — PAIRS is excluded in LIVE only by the long-only
    POSTURE. Its prior own cut was derived in PAPER from real fills; the
    persisted map is rewritten every pass, so dropping the cut here would
    reset PAIRS to its design sleeve after the next LIVE -> PAPER switch.
    The cut is carried; the disabled slot is still never written."""
    es = _FakeEngineState(
        {"sleeve_realloc_applied": {"targets": {"STRUCT_X": 0.05}}}
    )
    slot = _slot_reason(REQUIRES_SHORTING_LIVE_LONG_ONLY)
    slot.strategy.sleeve_pct = 0.05
    ctl_st, _ = await _control()
    st = _state(extra_slot=slot, extra_pnls=_SIP_STRONG, es=es)

    await run_sleeve_reallocation(st)

    assert slot.strategy.sleeve_pct == 0.05
    assert es.data["sleeve_realloc_applied"]["targets"]["STRUCT_X"] == 0.05
    # ... and carrying it never perturbs the primary book.
    assert _primary_sleeves(st) == pytest.approx(_primary_sleeves(ctl_st), abs=1e-12)


class _ReadFailsEngineState(_FakeEngineState):
    """Only the reallocator's OWN prior-map read fails; every other key (the
    drawdown throttle's state, read first) behaves normally, so the pass runs
    exactly as the control does."""

    async def get(self, key: str, default: Any = None) -> Any:
        if key == "sleeve_realloc_applied":
            raise RuntimeError("engine_state read failed")
        return await super().get(key, default)


@pytest.mark.asyncio
async def test_a_failed_prior_map_read_never_erases_the_carried_cut():
    """Review 3 — a FAILED read of the prior map is not an empty map. The pass
    rewrites the whole map at its end, so persisting after a failed read
    erased the carried PAIRS cut (the silent up-size the carry prevents). The
    pass still applies; the persisted map is left exactly as it was."""
    before = {"targets": {"STRUCT_X": 0.05}, "ts": "2026-09-01T00:00:00+00:00"}
    es = _ReadFailsEngineState({"sleeve_realloc_applied": dict(before)})
    slot = _slot_reason(REQUIRES_SHORTING_LIVE_LONG_ONLY)
    slot.strategy.sleeve_pct = 0.05
    st = _state(extra_slot=slot, extra_pnls=_SIP_STRONG, es=es)

    await run_sleeve_reallocation(st)

    assert es.data["sleeve_realloc_applied"] == before
    assert slot.strategy.sleeve_pct == 0.05
    # The pass itself ran: the primary book got its derived cuts.
    assert _primary_sleeves(st) == pytest.approx(_CONTROL, abs=1e-9)

    # Contrast: with a readable map the same pass rewrites it.
    es_ok = _FakeEngineState({"sleeve_realloc_applied": dict(before)})
    slot_ok = _slot_reason(REQUIRES_SHORTING_LIVE_LONG_ONLY)
    slot_ok.strategy.sleeve_pct = 0.05
    await run_sleeve_reallocation(
        _state(extra_slot=slot_ok, extra_pnls=_SIP_STRONG, es=es_ok)
    )
    assert es_ok.data["sleeve_realloc_applied"]["ts"] != before["ts"]
