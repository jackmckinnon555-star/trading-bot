"""P.63.A — conviction readiness (gap-to-graduation) surfacing.

`_conviction_row` adds a `readiness` block for OBSERVING scored strategies
showing how far each is from PROVEN (n vs MIN_TRADES, expectancy>0, Sharpe>=0)
+ a plain-English summary, so the operator can answer "why is X still
OBSERVING / how close is it?".
"""
from __future__ import annotations

from app.api.strategies import _conviction_row
from app.modules.strategies.conviction_gate import MIN_TRADES, ConvictionGate


def _gate(snapshot):
    g = ConvictionGate(mode="PAPER")
    g.snapshot = dict(snapshot)
    return g


def test_locked_strategy_reports_each_blocker():
    # P.76 — MOMENTUM_V2 is not in the proven set → LOCKED ($0); readiness shows
    # the gap to re-earning PROVEN.
    g = _gate({"MOMENTUM_V2": {"n": 13, "expectancy": -1.99, "sharpe": 0.1,
                               "source": "combined"}})
    row = _conviction_row(g, "MOMENTUM_V2")
    assert row["status"] == "LOCKED"
    r = row["readiness"]
    assert r["trades_needed"] == MIN_TRADES - 13
    assert r["expectancy_positive"] is False
    assert r["sharpe_ok"] is True  # 0.1 >= GRAD_SHARPE_MIN (0.10)
    assert any("more closed trade" in b for b in r["blockers"])
    assert any("expectancy must turn positive" in b for b in r["blockers"])
    assert "To re-earn (unlock):" in r["summary"]


def test_locked_but_overall_clears_bar_is_honest_about_recent_streak():
    # P.76 — a LOCKED strategy whose OVERALL record clears the bar was demoted
    # on a RECENT window (trailing-30 / fast-10), not the overall stats. The
    # summary must NOT claim "PROVEN imminent" — it explains the recent-streak
    # lock while noting it re-unlocks next eval. (Adversarial-review defect.)
    g = _gate({"DONCHIAN_SWING": {"n": 30, "expectancy": 3.0, "sharpe": 0.6,
                                  "source": "primary"}})
    row = _conviction_row(g, "DONCHIAN_SWING")
    assert row["status"] == "LOCKED"
    r = row["readiness"]
    assert r["trades_needed"] == 0
    assert r["expectancy_positive"] is True
    assert r["sharpe_ok"] is True
    assert r["significant"] is True
    assert r["blockers"] == []
    assert "recent losing streak" in r["summary"]
    assert "re-unlocks on the next conviction eval" in r["summary"]
    # Must NOT dishonestly imply it's simply about to be PROVEN.
    assert "PROVEN on the next conviction eval" not in r["summary"]


def test_proven_strategy_has_no_readiness_block():
    # P.76 — in the proven set AND clearing the strict bar → PROVEN (earned), no
    # gap-to-PROVEN readiness block.
    g = _gate({"PAIRS_STAT_ARB": {"n": 30, "expectancy": 3.0, "sharpe": 0.6,
                                  "source": "primary"}})  # PAIRS seeded + earns
    row = _conviction_row(g, "PAIRS_STAT_ARB")
    assert row["status"] == "PROVEN"
    assert "readiness" not in row


def test_non_scored_strategy_has_no_conviction_row():
    g = ConvictionGate(mode="PAPER")
    assert _conviction_row(g, "MOMENTUM_DEMO") is None  # non-scored stub
    assert _conviction_row(None, "MOMENTUM_V2") is None  # no gate (LIVE/tests)


def test_negative_sharpe_is_a_blocker():
    g = _gate({"RSI2_REVERSION": {"n": 30, "expectancy": 2.0, "sharpe": -0.3,
                                  "source": "primary"}})
    r = _conviction_row(g, "RSI2_REVERSION")["readiness"]
    assert r["sharpe_ok"] is False
    assert any("Sharpe must clear" in b for b in r["blockers"])


def test_weak_but_positive_sharpe_is_a_significance_blocker():
    """P.69 — a barely-positive Sharpe (SMALL_CAP-style noise) is now blocked on
    BOTH the Sharpe floor and the significance (t-stat) floor."""
    g = _gate({"SMALL_CAP_RUNNER": {"n": 28, "expectancy": 0.52, "sharpe": 0.007,
                                    "source": "combined"}})
    r = _conviction_row(g, "SMALL_CAP_RUNNER")["readiness"]
    assert r["sharpe_ok"] is False        # 0.007 < 0.10
    assert r["significant"] is False      # t ~ 0.04 < 0.5
    assert r["blockers"] != []


def test_sharpe_blocker_suppressed_for_tiny_sample():
    """P.75 (C2) — a per-trade Sharpe/t-stat on <5 closed trades is noise;
    surfacing "Sharpe must clear 0.10 (now +0.000)" reads as a measured zero.
    Below the 5-trade floor, only the honest trade-count blocker stands (the
    Sharpe + significance blocker text is withheld)."""
    g = _gate({"IBS_REVERSION": {"n": 2, "expectancy": 1.0, "sharpe": 0.0,
                                 "source": "combined"}})
    r = _conviction_row(g, "IBS_REVERSION")["readiness"]
    assert any("more closed trade" in b for b in r["blockers"])
    assert not any("Sharpe must clear" in b for b in r["blockers"])
    assert not any("t-stat" in b for b in r["blockers"])
    # The structured booleans still reflect reality (not yet clearing).
    assert r["sharpe_ok"] is False
    assert r["significant"] is False
