"""P.95 P1e — the code facts the operator-facing copy now claims.

The pre-real-money audit found three sentences in the desktop UI that
misdescribed a safety control. Every one of them was a case of the COPY
drifting away from the CODE with nothing holding them together, so the
fixes are worthless on their own — the next refactor re-opens the gap.

This file is the anchor on the Python side. Each test names the exact
operator-facing sentence it backs; the matching assertion that the
sentence still RENDERS lives in the frontend suite:

  frontend/src/components/drawers/SettingsDrawer.test.tsx
  frontend/src/components/drawers/HelpDrawer.test.tsx

Claim 1 — SettingsDrawer, Alerts section: "REQUIRED FOR LIVE".
Claim 2 — SettingsDrawer, EMAIL_ALERTS_TO hint: only the Reports card's
          "Send test email" button stamps the EMAIL channel verified.
Claim 3 — HelpDrawer, PromotionGate: overridable with a typed strategy id
          + a CRITICAL `LIVE_PROMOTION_OVERRIDE` audit row.
Claim 4 — HelpDrawer, DailyLossBreaker: the kill flag its KILL tiers write
          is clearable by a deliberate, audited operator action.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.modules.executor.live_trading_lock import LiveTradingLock
from app.modules.strategies.live_enable import (
    ALERT_MAX_AGE_DAYS,
    REASON_ALERT_STALE,
    REASON_ALERT_UNCONFIGURED,
    REASON_ALERT_UNVERIFIED,
    alert_channel_status,
    guarded_enable,
)

# Reuse the vetted state/orchestrator doubles rather than growing a second,
# subtly-different set that could pass while the real path fails.
from tests.unit.test_live_enable_path import _ES, _Audit, _orch, _state, _Strat

_ALERT_REASONS = {
    REASON_ALERT_UNVERIFIED,
    REASON_ALERT_STALE,
    REASON_ALERT_UNCONFIGURED,
}

BACKEND_APP = Path(__file__).resolve().parents[2] / "app"


# ─────────── Claim 1 — Alerts are REQUIRED FOR LIVE, not optional ───────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"confirm": True},
        {"confirm": True, "override": True, "typed": "A"},
        {"override": True, "typed": "A", "reason_note": "urgent"},
    ],
    ids=["confirm", "confirm+override", "override-only"],
)
async def test_no_verified_alert_channel_refuses_arming_by_every_route(kwargs, tmp_path):
    """Backs "Alerts · REQUIRED FOR LIVE".

    The old label read "OPTIONAL". It is not optional and — crucially —
    there is no operator flag that gets around it: the alert gate sits
    ABOVE confirm AND above the promotion override, so even the most
    emphatic caller is refused. The existing gate test only exercised
    `confirm=True`; this pins the ordering claim the copy now makes.
    """
    st = _state(
        orch=_orch(_Strat("A")),
        alert_verified_days_ago=None,  # nothing ever verified
        tmp_path=tmp_path,
    )
    out = await guarded_enable(st, "A", **kwargs)

    assert out.ok is False
    assert out.status == "refused"
    assert out.reasons == [REASON_ALERT_UNVERIFIED]
    # Nothing was armed and no override was consumed/audited.
    assert st.orchestrator.slots["A"].enabled is False
    assert out.override_used is False
    assert "LIVE_PROMOTION_OVERRIDE" not in st.audit_logger.actions()


@pytest.mark.asyncio
async def test_alert_verification_window_is_the_seven_days_the_copy_states(tmp_path):
    """The Alerts section tells the operator the verification lapses after
    7 days. That number is `ALERT_MAX_AGE_DAYS`, not a doc-only figure."""
    assert ALERT_MAX_AGE_DAYS == 7

    fresh = _state(
        orch=_orch(_Strat("A")),
        alert_verified_days_ago=ALERT_MAX_AGE_DAYS - 0.5,
        tmp_path=tmp_path,
    )
    assert (await alert_channel_status(fresh))["ok"] is True

    lapsed = _state(
        orch=_orch(_Strat("A")),
        alert_verified_days_ago=ALERT_MAX_AGE_DAYS + 0.5,
        tmp_path=tmp_path,
    )
    status = await alert_channel_status(lapsed)
    assert status["ok"] is False
    assert status["reason"] == REASON_ALERT_STALE
    assert status["max_age_days"] == ALERT_MAX_AGE_DAYS


# ───────── Claim 2 — only the test-email endpoint verifies EMAIL ─────────


@pytest.mark.asyncio
async def test_email_channel_needs_smtp_creds_and_a_recipient_not_env_vars(tmp_path):
    """Backs the corrected EMAIL_ALERTS_TO hint.

    The old hint said "SMTP server is configured server-side via env
    vars", which sent the operator hunting for a config file that has no
    bearing on the gate. What the gate actually reads is
    `_email_configured` → `load_email_config`: the keychain SMTP sender +
    password entered in the drawer's own "Email reports" section, plus a
    recipient. Absent those, an EMAIL stamp does NOT satisfy the gate.
    """
    es = _ES(
        alert_channel_verified={
            "channel": "email",
            "at": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
        }
    )
    st = _state(
        orch=_orch(_Strat("A")),
        es=es,
        alert_verified_days_ago=None,  # don't overwrite the stamp above
        slack_configured=False,
        tmp_path=tmp_path,
    )
    status = await alert_channel_status(st)
    assert status["channel"] == "email"
    assert status["ok"] is False
    # Verified recently, but the channel is not actually configured.
    assert status["reason"] == REASON_ALERT_UNCONFIGURED
    assert status["configured"]["email"] is False

    out = await guarded_enable(st, "A", confirm=True)
    assert out.ok is False and out.reasons[0] in _ALERT_REASONS


def test_only_the_reports_test_email_endpoint_stamps_the_email_channel():
    """Backs "only the Reports card's 'Send test email' button stamps the
    email channel as verified".

    The Alerts section has its own "Test" button, but it exercises SLACK
    (`testService: "slack"`). If a second module ever starts writing an
    `email` verification stamp, the hint becomes wrong again — so pin the
    writer set here rather than in prose.
    """
    writers: set[str] = set()
    for path in BACKEND_APP.rglob("*.py"):
        src = path.read_text(encoding="utf-8", errors="replace")
        if not re.search(r'["\']alert_channel_verified["\']', src):
            continue
        # Only count modules that WRITE an email-channel stamp.
        if re.search(r'["\']channel["\']\s*:\s*["\']email["\']', src):
            writers.add(path.relative_to(BACKEND_APP).as_posix())

    assert writers == {"api/reports.py"}, (
        "the EMAIL alert channel is stamped verified from somewhere other "
        f"than the Reports 'Send test email' endpoint: {sorted(writers)}. "
        "Update the SettingsDrawer EMAIL_ALERTS_TO hint to match."
    )


# ───────── Claim 3 — PromotionGate is overridable, not disqualifying ─────────


@pytest.mark.asyncio
async def test_promotion_gate_is_overridable_with_a_typed_id_and_critical_audit(
    db, tmp_path
):
    """Backs the corrected HelpDrawer PromotionGate row.

    The old copy said a strategy is "ineligible for live capital" until it
    clears the gate — an absolute that does not exist in the code. A
    failing gate is an OVERRIDE, not a disqualification: the operator
    types the strategy id and the arming proceeds, loudly.
    """
    audit = _Audit()
    st = _state(orch=_orch(_Strat("A")), db=db, audit=audit, tmp_path=tmp_path)

    blocked = await guarded_enable(st, "A", confirm=True)
    assert blocked.status == "needs_override"  # gate is FAILING
    assert st.orchestrator.slots["A"].enabled is False

    out = await guarded_enable(st, "A", override=True, typed="A")
    assert out.ok is True, out.reasons
    assert out.override_used is True
    assert st.orchestrator.slots["A"].enabled is True
    assert "LIVE_PROMOTION_OVERRIDE" in audit.actions()


# ───────── Claim 4 — the daily-loss kill flag IS operator-clearable ─────────


def test_kill_flag_written_by_a_kill_tier_is_operator_clearable(monkeypatch, tmp_path):
    """Backs the corrected HelpDrawer DailyLossBreaker row.

    The old copy said the breaker "can't be overridden". Its KILL_24H /
    KILL_7D tiers write a kill flag, and that flag is removable — the same
    drawer even advertises the "Clear flag" button that does it.
    """
    import app.modules.executor.live_trading_lock as ltl

    # Isolate: never touch the operator's real kill flag.
    monkeypatch.setattr(ltl, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")

    LiveTradingLock.write_kill_flag(
        until=datetime.now(UTC) + timedelta(days=7),
        tier="KILL_7D",
        reason="DAILY_LOSS_10PCT_7D",
        loss_pct=-0.104,
    )
    meta = LiveTradingLock.read_kill_flag_meta()
    assert meta is not None and meta["tier"] == "KILL_7D"

    LiveTradingLock.clear_kill_flag()
    assert LiveTradingLock.read_kill_flag_meta() is None
    # Idempotent — a second clear is not an error.
    LiveTradingLock.clear_kill_flag()


def test_clear_kill_flag_endpoint_exists_and_demands_an_explicit_confirm():
    """The "Clear flag" button the drawer points at is a real, deliberate,
    audited route — not an accidental one-click."""
    import inspect

    from app.api import live_lock

    paths = {
        r.path
        for r in live_lock.router.routes
        if getattr(r, "path", None) is not None
    }
    assert "/api/live-trading/clear-kill-flag" in paths, sorted(paths)

    src = inspect.getsource(live_lock.clear_kill_flag)
    assert "confirm_required" in src  # refuses without {"confirm": true}
    assert "audit_logger" in src  # and records who did it
