"""P.61 / P.76 — the /api/strategies conviction block surfaces a 3-way status
per strategy so the operator can see which strategies hold paper capital and
whether they've earned it:

  LOCKED   — not holding capital ($0; not yet unlocked or locked out).
  UNLOCKED — holds paper capital but has NOT earned the strict edge bar
             (trading on probation via the P.76 start-unlocked seed).
  PROVEN   — holds paper capital AND cleared the strict bar (a real edge).
  LIVE_GATED — LIVE (governed by the PromotionGate, not this overlay).
"""
from __future__ import annotations

from app.api.strategies import _conviction_row
from app.modules.strategies.conviction_gate import ConvictionGate


def test_conviction_row_none_when_no_gate():
    assert _conviction_row(None, "PAIRS_STAT_ARB") is None


def test_conviction_row_none_for_non_scored_stubs():
    # Conviction is a scored-strategy concept; the heartbeat / smoke stubs
    # carry no conviction block (no contradictory holds_capital/status).
    gate = ConvictionGate(mode="PAPER")
    assert _conviction_row(gate, "MOMENTUM_DEMO") is None
    assert _conviction_row(gate, "HELLO_WORLD") is None


def test_seeded_but_unproven_is_unlocked_not_proven():
    # P.76 — a strategy holding capital via the start-unlocked seed WITHOUT a
    # bar-clearing realized record is UNLOCKED (probation), never "PROVEN".
    gate = ConvictionGate(mode="PAPER")  # seeds {PAIRS_STAT_ARB, ORB_BREAKOUT}
    row = _conviction_row(gate, "PAIRS_STAT_ARB")
    assert row["status"] == "UNLOCKED"
    assert row["holds_capital"] is True
    # readiness (gap-to-PROVEN) is surfaced for an unlocked-but-unproven one.
    assert "readiness" in row


def test_in_proven_and_clears_bar_is_proven():
    # A genuine edge: n>=25, expectancy>0, Sharpe>=0.10, t-stat>=0.5.
    gate = ConvictionGate(mode="PAPER")
    gate.snapshot["ORB_BREAKOUT"] = {
        "n": 30, "expectancy": 3.0, "sharpe": 0.6, "source": "primary",
    }
    row = _conviction_row(gate, "ORB_BREAKOUT")
    assert row["status"] == "PROVEN"
    assert row["holds_capital"] is True
    assert "readiness" not in row  # PROVEN has no gap-to-PROVEN block


def test_in_proven_but_below_bar_is_unlocked():
    gate = ConvictionGate(mode="PAPER")
    gate.snapshot["PAIRS_STAT_ARB"] = {
        "n": 8, "expectancy": 0.5, "sharpe": 0.05, "source": "combined",
    }
    row = _conviction_row(gate, "PAIRS_STAT_ARB")
    assert row["status"] == "UNLOCKED"
    assert row["holds_capital"] is True


def test_not_in_proven_is_locked():
    gate = ConvictionGate(mode="PAPER")
    gate.snapshot["RSI2_REVERSION"] = {
        "n": 8, "expectancy": -1.2, "sharpe": -0.1, "source": "combined",
    }
    row = _conviction_row(gate, "RSI2_REVERSION")
    assert row["status"] == "LOCKED"
    assert row["holds_capital"] is False
    assert row["sample_n"] == 8
    assert row["realized_expectancy"] == -1.2
    assert row["source"] == "combined"
    assert "readiness" in row  # LOCKED shows how to re-earn


def test_conviction_row_live_gated():
    gate = ConvictionGate(mode="LIVE")
    row = _conviction_row(gate, "RSI2_REVERSION")
    assert row["status"] == "LIVE_GATED"
    assert row["holds_capital"] is True  # LIVE governed by PromotionGate


def test_low_cadence_graduate_renders_proven():
    # P.77.B1 — a strategy the evaluator graduated via the LOW-CADENCE bar
    # (n=12 over a 95-day span, strictly-higher per-trade floors) must render
    # PROVEN, not UNLOCKED — the display bar mirrors the evaluator's OR-branch.
    gate = ConvictionGate(mode="PAPER")
    gate.proven.add("IBS_REVERSION")
    gate.snapshot["IBS_REVERSION"] = {
        "n": 12, "expectancy": 5.0, "sharpe": 0.7, "source": "combined",
        "bar": "low_cadence", "span_days": 95.0,
    }
    row = _conviction_row(gate, "IBS_REVERSION")
    assert row["status"] == "PROVEN"
    assert row["bar"] == "low_cadence"
    assert row["span_days"] == 95.0
    assert "readiness" not in row


def test_readiness_targets_the_nearer_low_cadence_bar():
    # P.77.B1 — a span-qualified low-cadence record's readiness describes the
    # low-cadence bar (needs 12, Sharpe 0.15, t 1.0) instead of the
    # structurally-unreachable n>=25 standard bar.
    gate = ConvictionGate(mode="PAPER")
    gate.proven.add("RSI2_REVERSION")  # seeded/unlocked, not yet earned
    gate.snapshot["RSI2_REVERSION"] = {
        "n": 8, "expectancy": 2.0, "sharpe": 0.05, "source": "combined",
        "bar": "low_cadence", "span_days": 120.0,
    }
    row = _conviction_row(gate, "RSI2_REVERSION")
    assert row["status"] == "UNLOCKED"
    r = row["readiness"]
    assert r["bar"] == "low_cadence"
    assert r["min_trades"] == 12
    assert r["trades_needed"] == 4  # 12 - 8, not 25 - 8
    assert "0.15" in r["summary"]  # the low-cadence Sharpe floor, not 0.10


def test_readiness_keeps_standard_bar_when_span_unknown():
    # No span collected (older snapshot / test double) -> the standard bar
    # governs the readiness copy, exactly as before P.77.B1.
    gate = ConvictionGate(mode="PAPER")
    gate.snapshot["MOMENTUM_V2"] = {
        "n": 8, "expectancy": 0.5, "sharpe": 0.05, "source": "combined",
    }
    row = _conviction_row(gate, "MOMENTUM_V2")
    r = row["readiness"]
    assert r["bar"] == "standard"
    assert r["min_trades"] == 25
    assert r["trades_needed"] == 17


# ── P.78.A1 — the API trusts the evaluator's own bar verdicts and never
# recomputes them across a rounding boundary. ────────────────────────────────


def test_rounded_span_display_never_flips_status():
    """THE regression: a raw 89.97-day span (displayed as 90.0) with the
    evaluator's own verdicts meets_bar=False / span_qualified=False must
    render UNLOCKED. Before the fix the API recomputed qualification from the
    ROUNDED 90.0 and rendered a false PROVEN (self-contradicting
    bar:'standard' on the same row)."""
    gate = ConvictionGate(mode="PAPER")
    gate.proven.add("IBS_REVERSION")
    gate.snapshot["IBS_REVERSION"] = {
        # n=15, exp>0, sharpe 0.30 (t ~1.16) would clear the LOW-CADENCE bar
        # if the span qualified — the old recompute saw 90.0 and said it did.
        "n": 15, "expectancy": 2.0, "sharpe": 0.30, "source": "combined",
        "bar": "standard", "span_days": 89.97,
        "span_qualified": False, "meets_bar": False,
    }
    row = _conviction_row(gate, "IBS_REVERSION")
    assert row["status"] == "UNLOCKED"  # honest: holds capital, bar not met
    assert row["meets_bar"] is False
    assert row["span_days"] == 90.0  # display rounding is allowed…
    assert row["bar"] == "standard"  # …and no longer contradicts the status


def test_api_trusts_evaluator_meets_bar_over_recompute():
    """When the snapshot carries meets_bar, the API must NOT recompute: stats
    that would pass a recompute (n=30, exp 3.0, sharpe 0.6) with the
    evaluator's meets_bar=False stay UNLOCKED."""
    gate = ConvictionGate(mode="PAPER")
    gate.snapshot["ORB_BREAKOUT"] = {
        "n": 30, "expectancy": 3.0, "sharpe": 0.6, "source": "primary",
        "span_days": 120.0, "span_qualified": True, "meets_bar": False,
    }
    row = _conviction_row(gate, "ORB_BREAKOUT")
    assert row["status"] == "UNLOCKED"
    assert row["meets_bar"] is False


def test_raw_sharpe_boundary_display_rounds_up_status_stays_honest():
    """A raw sharpe of 0.1499 displays as 0.150 but must not clear the 0.15
    low-cadence floor: the evaluator's meets_bar=False governs; the display
    rounding is cosmetic only."""
    gate = ConvictionGate(mode="PAPER")
    gate.proven.add("RSI2_REVERSION")
    gate.snapshot["RSI2_REVERSION"] = {
        "n": 14, "expectancy": 1.5, "sharpe": 0.1499, "source": "combined",
        "bar": "standard", "span_days": 120.0,
        "span_qualified": True, "meets_bar": False,
    }
    row = _conviction_row(gate, "RSI2_REVERSION")
    assert row["status"] == "UNLOCKED"
    assert row["realized_sharpe"] == 0.15  # display
    assert row["meets_bar"] is False  # truth


def test_row_rounds_raw_snapshot_values_at_display():
    """Raw snapshot floats are rounded only at row emission (span 1dp,
    expectancy 4dp, sharpe 3dp)."""
    gate = ConvictionGate(mode="PAPER")
    gate.snapshot["MOMENTUM_V2"] = {
        "n": 30, "expectancy": 1.234567, "sharpe": 0.707106, "source": "primary",
        "bar": "standard", "span_days": 95.0499,
        "span_qualified": True, "meets_bar": True,
    }
    row = _conviction_row(gate, "MOMENTUM_V2")
    assert row["realized_expectancy"] == 1.2346
    assert row["realized_sharpe"] == 0.707
    assert row["span_days"] == 95.0


def test_fallback_recompute_when_snapshot_predates_verdict_keys():
    """Snapshots without span_qualified/meets_bar (test doubles / first
    request after upgrade) keep the legacy recompute path working."""
    gate = ConvictionGate(mode="PAPER")
    gate.proven.add("ORB_BREAKOUT")
    gate.snapshot["ORB_BREAKOUT"] = {
        "n": 30, "expectancy": 3.0, "sharpe": 0.6, "source": "primary",
    }
    row = _conviction_row(gate, "ORB_BREAKOUT")
    assert row["status"] == "PROVEN"
    assert row["meets_bar"] is True
