"""P.60.A — boot-time stuck-kill auto-clear decision.

DEMO clears any stuck kill; PAPER clears only auto-triggered (throttle /
breaker) kills and NEVER a manual operator kill; LIVE never auto-clears.
The operator's engine was stuck on a `drawdown_kill: 0.248` (auto) PAPER
kill — these tests pin the safety boundaries of the sweep.
"""
from __future__ import annotations

from app.lifespan import _auto_kill_clear_decision


def test_demo_clears_any_auto_kill():
    clear, label = _auto_kill_clear_decision(
        "DEMO", {"killed": True, "reason": "drawdown_kill: 0.248"}
    )
    assert clear is True
    assert label == "DEMO_STUCK_KILL_CLEARED_ON_BOOT"


def test_demo_clears_even_a_manual_kill():
    # DEMO is virtual money — a manual kill there is also swept.
    clear, _ = _auto_kill_clear_decision(
        "DEMO", {"killed": True, "engaged_by": "operator", "reason": "manual"}
    )
    assert clear is True


def test_paper_clears_auto_throttle_kill():
    """The operator's exact stuck state: a drawdown-throttle auto kill."""
    clear, label = _auto_kill_clear_decision(
        "PAPER", {"killed": True, "reason": "drawdown_kill: 0.248"}
    )
    assert clear is True
    assert label == "STUCK_AUTO_KILL_CLEARED_ON_BOOT"


def test_paper_clears_auto_breaker_kill():
    clear, _ = _auto_kill_clear_decision(
        "PAPER", {"killed": True, "reason": "DAILY_LOSS_5PCT"}
    )
    assert clear is True


def test_paper_clears_when_engaged_by_throttle():
    clear, _ = _auto_kill_clear_decision(
        "PAPER", {"killed": True, "engaged_by": "throttle", "reason": "x"}
    )
    assert clear is True


def test_paper_preserves_manual_operator_kill():
    """A deliberate operator kill must SURVIVE a PAPER restart."""
    clear, _ = _auto_kill_clear_decision(
        "PAPER", {"killed": True, "engaged_by": "operator", "reason": "manual"}
    )
    assert clear is False


def test_paper_preserves_unknown_reason_kill():
    """If we can't prove it was auto-triggered, leave it (fail safe)."""
    clear, _ = _auto_kill_clear_decision(
        "PAPER", {"killed": True, "reason": "something_unexpected"}
    )
    assert clear is False


def test_live_never_auto_clears():
    clear, _ = _auto_kill_clear_decision(
        "LIVE", {"killed": True, "reason": "drawdown_kill: 0.50"}
    )
    assert clear is False


def test_not_killed_is_noop():
    clear, _ = _auto_kill_clear_decision("PAPER", {"killed": False})
    assert clear is False
    clear2, _ = _auto_kill_clear_decision("DEMO", {})
    assert clear2 is False
