"""P.95 P1 — three ways the app could fail without telling anyone.

1. **A crash was completely silent.** The whole alert path is in-process,
   so a crash / OOM / Windows-update reboot notifies nobody — and the ~2h
   keep-alive Task Scheduler job then relaunches the app with the arm
   flag still valid for today, the toggle still on and the quiz still in
   date, so real-money trading RESUMES unattended with no indication a
   crash ever happened. A `clean_shutdown` flag turns that into a
   CRITICAL audit on the next boot.

2. **A dead market feed paged nobody.** `DATA_FEED_DEGRADED` is
   deliberately WARN-only so the ledger does not fill with overnight and
   weekend noise. That is right outside market hours and wrong during a
   LIVE session, where it means new entries have silently stopped.

3. **The new tick-stall and backup-failure signals** must be classified
   CRITICAL, or they inherit none of the existing badge / ledger / alert
   fan-out.
"""
from __future__ import annotations

import pytest

from app.api.health import is_critical_audit_action


# ─────────────── the new actions must be classified CRITICAL ───────────────


@pytest.mark.parametrize(
    "action",
    [
        "PROCESS_RESTART_UNEXPECTED",
        "STRATEGY_TICK_STALLED",
        "LOCAL_BACKUP_FAILED",
    ],
)
def test_new_signals_are_critical(action: str):
    """Classification is the whole integration: `_CRITICAL_EXACT` already
    drives the red health badge, the incident ledger and the alert
    fan-out, so getting an action into it is all the wiring needed."""
    assert is_critical_audit_action(action), (
        f"{action} is not classified CRITICAL, so it reaches nobody "
        "off-dashboard"
    )


@pytest.mark.parametrize(
    "action",
    [
        "STRATEGY_TICK_RECOVERED",
        "LOCAL_BACKUP_WRITTEN",
        "PROCESS_SHUTDOWN_CLEAN",
    ],
)
def test_recovery_signals_are_not_critical(action: str):
    """A recovery is not an emergency — it resolves one."""
    assert not is_critical_audit_action(action)


def test_recovery_pairs_cover_the_new_signals():
    """Each new CRITICAL needs its RECOVERED counterpart registered, or
    its incident stays open in the ledger forever."""
    from app.db.repos.incident_repo import RECOVERY_PAIRS

    assert RECOVERY_PAIRS.get("STRATEGY_TICK_RECOVERED") == "STRATEGY_TICK_STALLED"
    assert RECOVERY_PAIRS.get("LOCAL_BACKUP_WRITTEN") == "LOCAL_BACKUP_FAILED"


# ─────────────────── DATA_FEED_DEGRADED escalation ───────────────────


def test_data_feed_degraded_is_not_globally_critical():
    """Outside a LIVE session it must stay WARN — a feed blip overnight
    or at the weekend is not an emergency, and paging on it would train
    the operator to ignore the channel."""
    assert not is_critical_audit_action("DATA_FEED_DEGRADED")


@pytest.mark.parametrize(
    "mode,in_rth,expected",
    [
        ("LIVE", True, True),    # real money, market open, feed dead
        ("LIVE", False, False),  # overnight — noise
        # P.104 — PAPER now escalates in-session too. The old LIVE-only
        # rule is precisely why a dead websocket feed ran unnoticed from
        # 2026-09-18 to 2026-09-22: two full sessions of frozen core rings
        # behind an amber badge that never paged. PAPER is the book the
        # operator actually watches.
        ("PAPER", True, True),
        ("PAPER", False, False),  # off-hours still silent
        # DEMO prices are synthetic — a "dead feed" there means nothing.
        ("DEMO", True, False),
        ("DEMO", False, False),
    ],
)
def test_data_feed_degraded_escalates_in_a_trading_session(
    mode: str, in_rth: bool, expected: bool
):
    from app.api.health import is_critical_in_context

    assert (
        is_critical_in_context("DATA_FEED_DEGRADED", mode=mode, in_rth=in_rth)
        is expected
    )


def test_context_helper_never_downgrades_a_global_critical():
    """Context may ESCALATE, never de-escalate — a kill switch is critical
    at 3am on a Sunday in DEMO."""
    from app.api.health import is_critical_in_context

    for mode in ("DEMO", "PAPER", "LIVE"):
        for in_rth in (True, False):
            assert is_critical_in_context(
                "KILL_SWITCH_ENGAGED", mode=mode, in_rth=in_rth
            ) is True
