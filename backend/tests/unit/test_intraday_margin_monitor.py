"""Unit tests for app.modules.risk.intraday_margin_monitor.IntradayMarginMonitor.

Covers the post-PDT intraday-margin gate: exposure-ratio allow/block, the
zero-equity edge, pending/new-position-value inclusion, the legacy-PDT fallback
(flag + broker enforcement), and the rolling day-trade purge window.

Assertions reflect the CURRENT behavior of the module as read on 2026-06-30.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.modules.risk.intraday_margin_monitor import (
    DEFAULT_INTRADAY_MAX_RATIO,
    PDT_MAX_DAY_TRADES,
    PDT_TRADE_WINDOW_DAYS,
    IntradayMarginMonitor,
    MarginCheck,
)


# --------------------------------------------------------------------------- #
# Construction / defaults
# --------------------------------------------------------------------------- #
def test_defaults():
    m = IntradayMarginMonitor()
    assert m.intraday_max_ratio == DEFAULT_INTRADAY_MAX_RATIO == 4.0
    assert m.pdt_rule_active is True
    assert m.day_trade_count() == 0


def test_custom_ratio_and_flag():
    m = IntradayMarginMonitor(intraday_max_ratio=2.5, pdt_rule_active=False)
    assert m.intraday_max_ratio == 2.5
    assert m.pdt_rule_active is False


# --------------------------------------------------------------------------- #
# check() — exposure ratio within limit -> allowed
# --------------------------------------------------------------------------- #
def test_check_allows_within_limit():
    m = IntradayMarginMonitor(intraday_max_ratio=4.0)
    # (100_000 + 50_000) / 100_000 = 1.5 <= 4.0
    res = m.check(
        equity=100_000.0,
        sum_open_market_value=100_000.0,
        new_position_value=50_000.0,
    )
    assert isinstance(res, MarginCheck)
    assert res.allowed is True
    assert res.reason == "ok"
    assert res.ratio == 1.5
    assert res.cap_ratio == 4.0
    assert res.legacy_pdt_count == 0


def test_check_allows_exactly_at_limit():
    # ratio == cap is NOT a breach (strict > used). 400_000 / 100_000 == 4.0
    m = IntradayMarginMonitor(intraday_max_ratio=4.0)
    res = m.check(
        equity=100_000.0,
        sum_open_market_value=300_000.0,
        new_position_value=100_000.0,
    )
    assert res.allowed is True
    assert res.reason == "ok"
    assert res.ratio == 4.0


# --------------------------------------------------------------------------- #
# check() — exposure ratio exceeds limit -> blocked with reason
# --------------------------------------------------------------------------- #
def test_check_blocks_above_limit():
    m = IntradayMarginMonitor(intraday_max_ratio=4.0)
    # (300_000 + 200_000) / 100_000 = 5.0 > 4.0
    res = m.check(
        equity=100_000.0,
        sum_open_market_value=300_000.0,
        new_position_value=200_000.0,
    )
    assert res.allowed is False
    assert res.ratio == 5.0
    assert res.cap_ratio == 4.0
    # reason format: intraday_margin_breach(5.00>4.00)
    assert res.reason == "intraday_margin_breach(5.00>4.00)"
    assert res.legacy_pdt_count == 0


def test_check_block_reason_formatting_two_decimals():
    m = IntradayMarginMonitor(intraday_max_ratio=3.0)
    # (200_000 + 100_000) / 90_000 = 3.3333...  -> formatted 3.33>3.00
    res = m.check(
        equity=90_000.0,
        sum_open_market_value=200_000.0,
        new_position_value=100_000.0,
    )
    assert res.allowed is False
    assert res.reason == "intraday_margin_breach(3.33>3.00)"


# --------------------------------------------------------------------------- #
# check() — equity <= 0 / zero-equity edge
# --------------------------------------------------------------------------- #
def test_check_zero_equity():
    m = IntradayMarginMonitor()
    res = m.check(equity=0.0, sum_open_market_value=10_000.0, new_position_value=5_000.0)
    assert res.allowed is False
    assert res.reason == "zero_equity"
    assert res.ratio == 0.0
    assert res.cap_ratio == DEFAULT_INTRADAY_MAX_RATIO
    assert res.legacy_pdt_count == 0


def test_check_negative_equity():
    m = IntradayMarginMonitor(intraday_max_ratio=4.0)
    res = m.check(equity=-1.0, sum_open_market_value=10_000.0, new_position_value=0.0)
    assert res.allowed is False
    assert res.reason == "zero_equity"
    assert res.ratio == 0.0
    assert res.cap_ratio == 4.0


# --------------------------------------------------------------------------- #
# check() — pending / new_position_value inclusion + negative clamp
# --------------------------------------------------------------------------- #
def test_new_position_value_is_included_in_ratio():
    m = IntradayMarginMonitor(intraday_max_ratio=4.0)
    # Without the new position: 100_000/100_000 = 1.0 (would pass)
    # With a large new position pushing over the cap.
    res = m.check(
        equity=100_000.0,
        sum_open_market_value=100_000.0,
        new_position_value=350_000.0,
    )
    # (100_000 + 350_000) / 100_000 = 4.5 > 4.0
    assert res.ratio == 4.5
    assert res.allowed is False


def test_negative_new_position_value_clamped_to_zero():
    # max(0.0, new_position_value) -> negative contributes nothing.
    m = IntradayMarginMonitor(intraday_max_ratio=4.0)
    res = m.check(
        equity=100_000.0,
        sum_open_market_value=200_000.0,
        new_position_value=-500_000.0,
    )
    # proposed = 200_000 + max(0, -500_000) = 200_000 ; ratio = 2.0
    assert res.ratio == 2.0
    assert res.allowed is True
    assert res.reason == "ok"


# --------------------------------------------------------------------------- #
# record_day_trade / day_trade_count / _purge_old — rolling window
# --------------------------------------------------------------------------- #
def test_record_day_trade_increments_count():
    m = IntradayMarginMonitor()
    now = datetime.now(UTC)
    m.record_day_trade(ts=now)
    m.record_day_trade(ts=now)
    assert m.day_trade_count() == 2


def test_record_day_trade_default_ts_now():
    m = IntradayMarginMonitor()
    m.record_day_trade()  # ts=None -> datetime.now(UTC)
    assert m.day_trade_count() == 1


def test_purge_drops_trades_outside_window():
    m = IntradayMarginMonitor()
    now = datetime.now(UTC)
    # Older than the 5-day window -> should be purged.
    old = now - timedelta(days=PDT_TRADE_WINDOW_DAYS + 1)
    m.record_day_trade(ts=old)
    # Recording a fresh trade triggers _purge_old(n) with n=fresh ts,
    # so the stale one is dropped immediately.
    m.record_day_trade(ts=now)
    assert m.day_trade_count() == 1


def test_purge_keeps_trades_inside_window():
    m = IntradayMarginMonitor()
    now = datetime.now(UTC)
    recent = now - timedelta(days=PDT_TRADE_WINDOW_DAYS - 1)
    m.record_day_trade(ts=recent)
    m.record_day_trade(ts=now)
    assert m.day_trade_count() == 2


def test_purge_boundary_exactly_at_cutoff_is_kept():
    # cutoff = now - 5d ; purge drops entries STRICTLY < cutoff.
    # An entry at exactly cutoff is NOT dropped.
    m = IntradayMarginMonitor()
    now = datetime.now(UTC)
    at_cutoff = now - timedelta(days=PDT_TRADE_WINDOW_DAYS)
    m._recent_day_trades.append(at_cutoff)
    m._purge_old(now)
    assert len(m._recent_day_trades) == 1


def test_purge_old_directly_removes_all_stale():
    m = IntradayMarginMonitor()
    base = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)
    for d in (20, 15, 10):
        m._recent_day_trades.append(base - timedelta(days=d))
    # All three are older than 5 days relative to base.
    m._purge_old(base)
    assert len(m._recent_day_trades) == 0


# --------------------------------------------------------------------------- #
# Legacy PDT fallback — only when flag active AND broker enforces
# --------------------------------------------------------------------------- #
def test_legacy_pdt_block_when_flag_and_broker_and_count_and_low_equity():
    m = IntradayMarginMonitor(intraday_max_ratio=4.0, pdt_rule_active=True)
    now = datetime.now(UTC)
    for _ in range(PDT_MAX_DAY_TRADES):  # 3 day trades -> count >= 3
        m.record_day_trade(ts=now)
    # Ratio within limit so the margin gate passes; PDT gate should fire.
    res = m.check(
        equity=10_000.0,  # < 25_000
        sum_open_market_value=5_000.0,
        new_position_value=1_000.0,
        broker_legacy_pdt_enforced=True,
    )
    assert res.allowed is False
    assert res.reason == f"legacy_pdt_block({PDT_MAX_DAY_TRADES}_in_{PDT_TRADE_WINDOW_DAYS}d)"
    assert res.legacy_pdt_count == PDT_MAX_DAY_TRADES
    assert res.cap_ratio == 4.0


def test_legacy_pdt_not_triggered_when_broker_not_enforcing():
    m = IntradayMarginMonitor(pdt_rule_active=True)
    now = datetime.now(UTC)
    for _ in range(PDT_MAX_DAY_TRADES):
        m.record_day_trade(ts=now)
    res = m.check(
        equity=10_000.0,
        sum_open_market_value=5_000.0,
        new_position_value=1_000.0,
        broker_legacy_pdt_enforced=False,  # default
    )
    assert res.allowed is True
    assert res.reason == "ok"
    assert res.legacy_pdt_count == PDT_MAX_DAY_TRADES


def test_legacy_pdt_not_triggered_when_flag_inactive():
    m = IntradayMarginMonitor(pdt_rule_active=False)
    now = datetime.now(UTC)
    for _ in range(PDT_MAX_DAY_TRADES):
        m.record_day_trade(ts=now)
    res = m.check(
        equity=10_000.0,
        sum_open_market_value=5_000.0,
        new_position_value=1_000.0,
        broker_legacy_pdt_enforced=True,
    )
    assert res.allowed is True
    assert res.reason == "ok"


def test_legacy_pdt_not_triggered_when_equity_at_or_above_25k():
    m = IntradayMarginMonitor(pdt_rule_active=True)
    now = datetime.now(UTC)
    for _ in range(PDT_MAX_DAY_TRADES):
        m.record_day_trade(ts=now)
    # equity == 25_000 -> NOT < 25_000, so PDT block does not fire.
    res = m.check(
        equity=25_000.0,
        sum_open_market_value=5_000.0,
        new_position_value=1_000.0,
        broker_legacy_pdt_enforced=True,
    )
    assert res.allowed is True
    assert res.reason == "ok"


def test_legacy_pdt_not_triggered_when_count_below_threshold():
    m = IntradayMarginMonitor(pdt_rule_active=True)
    now = datetime.now(UTC)
    for _ in range(PDT_MAX_DAY_TRADES - 1):  # only 2 -> below the 3 threshold
        m.record_day_trade(ts=now)
    res = m.check(
        equity=10_000.0,
        sum_open_market_value=5_000.0,
        new_position_value=1_000.0,
        broker_legacy_pdt_enforced=True,
    )
    assert res.allowed is True
    assert res.reason == "ok"
    assert res.legacy_pdt_count == PDT_MAX_DAY_TRADES - 1


def test_margin_breach_takes_precedence_over_pdt():
    # Even with PDT conditions met, the margin breach is checked first.
    m = IntradayMarginMonitor(intraday_max_ratio=4.0, pdt_rule_active=True)
    now = datetime.now(UTC)
    for _ in range(PDT_MAX_DAY_TRADES):
        m.record_day_trade(ts=now)
    res = m.check(
        equity=10_000.0,
        sum_open_market_value=60_000.0,  # 60_000 / 10_000 = 6.0 > 4.0
        new_position_value=0.0,
        broker_legacy_pdt_enforced=True,
    )
    assert res.allowed is False
    assert res.reason.startswith("intraday_margin_breach(")
    assert res.ratio == 6.0
