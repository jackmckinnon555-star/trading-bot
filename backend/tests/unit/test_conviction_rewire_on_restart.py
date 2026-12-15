"""P.62 — _rewire_conviction_gate must FAIL CLOSED.

A soft_restart that loses the conviction gate (returns None) would leave the
rebuilt orchestrator un-gated → every unproven strategy resumes trading full
capital (the exact bleed P.61 stops). So the rewire must ALWAYS return a gate,
even when the happy path raises.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.api.settings import _rewire_conviction_gate
from app.modules.strategies.conviction_gate import ConvictionGate


def test_reuses_surviving_gate_and_refreshes_mode():
    existing = ConvictionGate(mode="DEMO")
    existing.proven.add("RSI2_REVERSION")
    state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"), conviction_gate=existing
    )
    gate = _rewire_conviction_gate(state)
    assert gate is existing  # reused (keeps the proven set the evaluator built)
    assert gate.mode == "PAPER"  # refreshed
    assert "RSI2_REVERSION" in gate.proven
    assert state.conviction_gate is gate


def test_builds_fresh_gate_from_the_saved_proven_set_when_none():
    """P.101 review 19 — a fresh gate is empty-seeded and hydrated from the
    saved proven set (soft_restart reads ``conviction_proven_ids`` into
    ``state._conviction_ids_for_rebuild``). Before round 19 it came back with
    the default {PAIRS_STAT_ARB, ORB_BREAKOUT} seed, which predates the P.73
    real-price cutover (those were proven on random-walk prices)."""
    state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"),
        conviction_gate=None,
        _conviction_ids_for_rebuild=["RSI2_REVERSION"],
    )
    gate = _rewire_conviction_gate(state)
    assert gate is not None
    assert gate.is_proven("RSI2_REVERSION")  # the saved set
    assert not gate.is_proven("PAIRS_STAT_ARB")  # the old seed is not resurrected
    assert not gate.is_proven("ORB_BREAKOUT")
    assert not gate.is_proven("MOMENTUM_V2")  # unproven still gated


def test_fresh_gate_with_no_saved_set_proves_nothing():
    """P.101 review 19 — with no saved proven set (never evaluated, or the
    read failed) a fresh gate proves nothing: every scored strategy stays at
    $0 until the conviction loop evaluates it. Refusing more, not less."""
    state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"), conviction_gate=None
    )
    gate = _rewire_conviction_gate(state)
    assert isinstance(gate, ConvictionGate)
    assert gate.proven == set()
    assert not gate.is_proven("PAIRS_STAT_ARB")
    assert not gate.is_proven("ORB_BREAKOUT")


def test_fails_closed_on_exception():
    # Force the happy-path to raise (mode setter blows up) — the rewire must
    # still hand back a fresh SEEDED gate, never None.
    class _RaisingGate:
        @property
        def mode(self):
            return "PAPER"

        @mode.setter
        def mode(self, v):
            raise RuntimeError("boom")

    state = SimpleNamespace(
        settings=SimpleNamespace(mode="PAPER"), conviction_gate=_RaisingGate()
    )
    gate = _rewire_conviction_gate(state)
    assert isinstance(gate, ConvictionGate)  # NOT None — fail closed
    # P.101 review 19 — the fresh gate is empty-seeded (no saved set here),
    # never the stale {PAIRS_STAT_ARB, ORB_BREAKOUT} default.
    assert not gate.is_proven("PAIRS_STAT_ARB")
    assert not gate.is_proven("MOMENTUM_V2")  # unproven gated
