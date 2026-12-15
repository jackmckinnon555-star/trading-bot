"""P.100 P0.6 + B4 + B5 — the screen where real capital is committed.

P0.6. `EnableStrategyConfirm.tsx` built its lookup set with
`r.split("(")[0]`, but the gate formats every detailed reason after `": "`.
So each detailed reason missed its copy key AND its pass/fail tick — a
strategy failing days, trades, realized-Sharpe ratio, slippage and breaker
criteria rendered a checklist of GREEN ticks beside a "NOT MET" banner.
The fix is to stop parsing reasons in the browser: the gate now emits a
`criteria` array (key / label / status / detail) with a third honest state
— `not_evaluated` — for the criteria that genuinely abstain.

B4. A typed override never expired and its replay was not audited.

B5. PAIRS_STAT_ARB's stored backtest Sharpe of 34.864 comes from a seeded
random-number fixture (a geometric random walk plus an OU spread, n=16,
100% win rate, 0% drawdown). Only synthetic BAR SOURCES were excluded, so
it counted as a real baseline.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from app.modules.strategies.promotion_gate import (
    CRITERIA,
    REASON_CODES,
    PromotionGate,
    StrategyPromotionInputs,
    reason_code,
)


def _inputs(**kw):
    base = dict(
        strategy_id="X",
        paper_start_date=None,
        paper_trades_count=0,
        realized_sharpe=None,
        realized_slippage_bps_p50=None,
        backtest_sharpe=None,
        backtest_slippage_bps_estimate=None,
        breaker_fires_in_window=0,
        mode="LIVE",
    )
    base.update(kw)
    return StrategyPromotionInputs(**base)


def _by_key(decision):
    return {c["key"]: c for c in decision.criteria}


# ───────────────────────── P0.6 — reason codes ────────────────────────────


def test_reason_code_strips_the_detail_after_the_colon():
    assert reason_code("insufficient_paper_days: 3 < 30") == "insufficient_paper_days"
    assert reason_code("breaker_fires_in_window: 3") == "breaker_fires_in_window"
    assert reason_code("no_backtest_sharpe_recorded") == "no_backtest_sharpe_recorded"


def test_every_reason_the_gate_can_emit_has_a_registered_code():
    """The root of the bug: a reason with no copy key rendered as a PASS.
    Walk the module source so a new reason cannot ship without one."""
    import inspect
    import re

    import app.modules.strategies.promotion_gate as pg

    src = inspect.getsource(pg.PromotionGate.can_promote)
    emitted = set()
    # reasons.append("literal") and reasons.append(f"literal: ...")
    for m in re.finditer(r'reasons\.append\(\s*\n?\s*f?"([a-z_]+)', src):
        emitted.add(m.group(1))
    # The three bypasses are returned inline, not appended.
    emitted |= {"mode_demo_bypass", "mode_paper_bypass", "mode_baseline_bypass"}
    missing = sorted(emitted - set(REASON_CODES))
    assert not missing, f"reason codes with no criterion mapping: {missing}"


def test_all_seven_criteria_are_described():
    assert len(CRITERIA) == 7
    keys = [c.key for c in CRITERIA]
    assert keys == [
        "paper_days",
        "paper_trades",
        "backtest_sharpe",
        "realized_vs_backtest",
        "slippage",
        "no_breaker_fires",
        "record_recency",
    ]
    for c in CRITERIA:
        assert c.label and c.codes


def test_a_failing_criterion_renders_as_a_failure_not_a_tick():
    """The exact operator-facing bug: five failed criteria used to render
    five green ticks."""
    d = PromotionGate().can_promote(
        _inputs(
            paper_start_date=datetime.now(UTC) - timedelta(days=3),
            paper_trades_count=4,
            backtest_sharpe=0.1,
            breaker_fires_in_window=3,
        )
    )
    assert d.allowed is False
    c = _by_key(d)
    assert c["paper_days"]["status"] == "fail"
    assert c["paper_trades"]["status"] == "fail"
    assert c["backtest_sharpe"]["status"] == "fail"
    assert c["no_breaker_fires"]["status"] == "fail"
    # And the detail survives, so the operator sees the gap.
    assert "3 < 30" in (c["paper_days"]["detail"] or "")
    assert "3" in (c["no_breaker_fires"]["detail"] or "")


def test_slippage_always_abstains_rather_than_claiming_a_pass():
    """`backtest_slippage_bps_estimate` is hardcoded None upstream, so this
    criterion can never be evaluated — rendering it as a satisfied row was
    a claim the data does not support."""
    d = PromotionGate().can_promote(_inputs(realized_slippage_bps_p50=4.0))
    assert _by_key(d)["slippage"]["status"] == "not_evaluated"


def test_realized_ratio_abstains_when_there_is_no_realized_record():
    d = PromotionGate().can_promote(_inputs(backtest_sharpe=1.0))
    c = _by_key(d)["realized_vs_backtest"]
    assert c["status"] == "not_evaluated"
    assert "no_realized" in (c["detail"] or "").lower()


def test_record_recency_abstains_without_a_last_exit():
    d = PromotionGate().can_promote(_inputs())
    assert _by_key(d)["record_recency"]["status"] == "not_evaluated"


def test_a_fully_satisfied_gate_reports_every_criterion_pass_or_abstain():
    now = datetime.now(UTC)
    d = PromotionGate().can_promote(
        _inputs(
            paper_start_date=now - timedelta(days=40),
            paper_trades_count=40,
            backtest_sharpe=1.0,
            realized_sharpe=0.3,
            realized_sharpe_annualized=0.9,
            paper_last_exit=now - timedelta(days=1),
            now=now,
        )
    )
    assert d.allowed is True
    for c in d.criteria:
        assert c["status"] in ("pass", "not_evaluated")


def test_bypassed_modes_report_criteria_as_not_evaluated():
    d = PromotionGate().can_promote(_inputs(mode="PAPER"))
    assert d.allowed is True
    assert all(c["status"] == "not_evaluated" for c in d.criteria)
    assert d.reason_codes == ["mode_paper_bypass"]


def test_decision_carries_flat_reason_codes_too():
    d = PromotionGate().can_promote(
        _inputs(paper_start_date=datetime.now(UTC) - timedelta(days=3))
    )
    assert "insufficient_paper_days" in d.reason_codes
    assert all(":" not in c for c in d.reason_codes)


# ───────────── B5 — a seeded-RNG fixture is not a real baseline ───────────


def test_fixture_bar_sources_are_not_a_real_backtest_baseline(tmp_path):
    from app.modules.strategies.track_record_writer import load_backtest_sharpes

    (tmp_path / "pairs-results.json").write_text(
        json.dumps(
            {
                "strategy_id": "PAIRS_STAT_ARB",
                "bar_source": "pairs_replay",
                "sharpe_net_annualized": 34.864,
                "verdict": "EDGE_DETECTED",
                "finished_at": "2026-09-01T00:00:00+00:00",
            }
        )
    )
    out = load_backtest_sharpes(tmp_path)
    assert out.get("PAIRS_STAT_ARB") is None, (
        "a seeded random-number fixture must not act as a real baseline"
    )


def test_a_real_bar_source_still_counts(tmp_path):
    from app.modules.strategies.track_record_writer import load_backtest_sharpes

    (tmp_path / "r-results.json").write_text(
        json.dumps(
            {
                "strategy_id": "RSI2_REVERSION",
                "bar_source": "daily_replay",
                "sharpe_net_annualized": 0.63,
                "finished_at": "2026-09-01T00:00:00+00:00",
            }
        )
    )
    assert load_backtest_sharpes(tmp_path)["RSI2_REVERSION"] == pytest.approx(0.63)


def test_fixture_sourced_record_fails_criterion_three_honestly():
    """With the fixture Sharpe nulled, PAIRS fails on "no backtest recorded"
    — the truth — instead of demanding a realized annualized Sharpe of
    17.43 that no strategy could ever clear."""
    d = PromotionGate().can_promote(_inputs(backtest_sharpe=None))
    c = _by_key(d)["backtest_sharpe"]
    assert c["status"] == "fail"
    assert reason_code(c["detail"] or "") in ("", "no_backtest_sharpe_recorded")


# ──────────────── B4 — a typed override expires, and is audited ───────────


def test_an_override_record_expires():
    from app.modules.strategies.live_enable import override_is_valid

    now = datetime.now(UTC)
    fresh = {"override": True, "at": (now - timedelta(days=2)).isoformat()}
    stale = {"override": True, "at": (now - timedelta(days=9)).isoformat()}
    assert override_is_valid(fresh, now=now) is True
    assert override_is_valid(stale, now=now) is False


def test_an_explicit_expiry_wins_over_the_stamp():
    from app.modules.strategies.live_enable import override_is_valid

    now = datetime.now(UTC)
    rec = {
        "override": True,
        "at": (now - timedelta(days=30)).isoformat(),
        "expires_at": (now + timedelta(days=1)).isoformat(),
    }
    assert override_is_valid(rec, now=now) is True


def test_a_pre_p50_1_record_with_no_stamp_is_treated_as_expired():
    from app.modules.strategies.live_enable import override_is_valid

    assert override_is_valid({"override": True}, now=datetime.now(UTC)) is False


def test_a_non_override_record_is_unaffected():
    from app.modules.strategies.live_enable import override_is_valid

    assert override_is_valid({"enabled": True}, now=datetime.now(UTC)) is True


def test_override_replay_is_a_critical_audit_action():
    from app.api.health import is_critical_audit_action

    assert is_critical_audit_action("LIVE_PROMOTION_OVERRIDE_REPLAYED") is True
