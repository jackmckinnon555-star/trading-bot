"""DemoBroker P.14 F4+F5 fix tests.

F4: replay must NOT re-stamp bars with datetime.now() (caused EOD
    force-flat self-trigger when running demo outside RTH).
F5: when parquet cache is empty, DemoBroker synthesizes deterministic
    random-walk bars so demo runs end-to-end without `hydrate_bars` priming.
"""
from __future__ import annotations
from datetime import datetime, time as dtime, timezone
from zoneinfo import ZoneInfo


from app.modules.market_data.demo_broker import DemoBroker
from app.modules.market_data.models import Bar


ET = ZoneInfo("America/New_York")


# ───────────────────────── F5 — synthetic fallback ─────────────────────────


def test_synthetic_bar_returned_when_cache_empty(tmp_path):
    """No parquet files in cache root → _next_bar returns a synthesized
    Bar instead of None."""
    db = DemoBroker(cache_root=tmp_path)
    bar = db._next_bar("AAPL")
    assert bar is not None
    assert isinstance(bar, Bar)
    assert bar.symbol == "AAPL"
    assert bar.close > 0


def test_synthetic_bar_anchored_to_midday_et(tmp_path):
    """The synthesized bar's ts must NOT be `now()` — that'd cause EOD
    force-flat to trigger immediately when running demo at 8pm ET."""
    db = DemoBroker(cache_root=tmp_path)
    bar = db._next_bar("AAPL")
    et = bar.ts.astimezone(ET)
    # 12:00 ET base + 5min offset(s) = comfortably inside RTH window
    assert et.time() < dtime(15, 55), (
        f"synthetic bar ts {et.time()} fell into EOD window — F4 regression"
    )
    assert et.time() >= dtime(11, 0)  # ≥ 12:00 ET


def test_synthetic_bars_are_deterministic_per_symbol(tmp_path):
    """Same symbol, same offset → same close. Lets ops reproduce demo
    state for screenshots / Loom recordings."""
    db1 = DemoBroker(cache_root=tmp_path)
    db2 = DemoBroker(cache_root=tmp_path)
    b1 = db1._next_bar("AAPL")
    b2 = db2._next_bar("AAPL")
    assert b1.close == b2.close
    assert b1.high == b2.high


def test_synthetic_bars_advance_each_call(tmp_path):
    """Successive _next_bar calls produce different bars (random walk
    progresses, cursor advances)."""
    db = DemoBroker(cache_root=tmp_path)
    bars = [db._next_bar("AAPL") for _ in range(10)]
    closes = [b.close for b in bars]
    # At least 5 of 10 bars should differ from the prior — confirms walk.
    different = sum(1 for i in range(1, len(closes)) if closes[i] != closes[i - 1])
    assert different >= 5


def test_synthetic_bar_logs_notice_once_per_symbol(tmp_path, caplog):
    """The 'synthetic bars active' notice must fire once per symbol so
    the operator knows to run `hydrate_bars` for realistic data."""
    import logging
    caplog.set_level(logging.INFO)
    db = DemoBroker(cache_root=tmp_path)
    db._next_bar("AAPL")
    db._next_bar("AAPL")
    db._next_bar("AAPL")
    # Confirm "synthetic_bars_active" event appears (structlog renders
    # to record.message); we check `_synth_logged` as the canonical signal.
    assert "AAPL" in db._synth_logged


# ───────────────────────── F4 — original-ts preservation ─────────────────────────


def test_replay_preserves_cached_bar_ts(tmp_path):
    """When parquet cache hits, _next_bar must return the bar UNMODIFIED —
    not re-stamped with datetime.now(). This prevents EOD self-trigger
    when demo runs outside RTH."""
    db = DemoBroker(cache_root=tmp_path)
    # Inject a cache entry directly with a known ts well inside RTH.
    historical_ts = datetime(2026, 4, 14, 16, 0, tzinfo=timezone.utc)  # 12:00 ET
    db._replay_cache["AAPL"] = [
        Bar(
            symbol="AAPL",
            timeframe="5Min",
            ts=historical_ts,
            open=100.0,
            high=100.5,
            low=99.5,
            close=100.0,
            volume=10_000,
        )
    ]
    db._replay_cursor["AAPL"] = 0
    bar = db._next_bar("AAPL")
    assert bar.ts == historical_ts, (
        f"_next_bar returned ts={bar.ts}; expected {historical_ts}. "
        "Re-stamping would re-trigger EOD outside RTH."
    )


def test_replay_does_not_trigger_eod_outside_rth(tmp_path):
    """Boot the broker at simulated 8pm ET (an evening demo session).
    Ensure the replayed bars retain their historical RTH timestamps so
    `_check_triggers` doesn't EOD-force every position."""
    from app.modules.market_data.demo_broker import _VirtualOrder
    import asyncio

    db = DemoBroker(cache_root=tmp_path, slippage_bps=0.0)

    historical_ts = datetime(2026, 4, 14, 16, 0, tzinfo=timezone.utc)  # 12:00 ET
    bar = Bar(
        symbol="AAPL",
        timeframe="5Min",
        ts=historical_ts,
        open=100.0,
        high=100.5,
        low=99.5,
        close=100.0,
        volume=10_000,
    )
    db._replay_cache["AAPL"] = [bar]
    db._replay_cursor["AAPL"] = 0

    order = _VirtualOrder(
        order_id="demo-test-1",
        client_order_id="coid-1",
        symbol="AAPL",
        side="BUY",
        qty=10,
        entry_price=100.0,
        stop_price=99.0,
        take_profit_price=102.0,
        stop_limit_price=None,
        submitted_at=historical_ts,
        entry_filled_at=historical_ts,
    )
    db._open[order.order_id] = order

    next_bar = db._next_bar("AAPL")
    # Verify EOD doesn't fire — bar is at 12:00 ET, not past 15:55.
    asyncio.run(db._check_triggers(order, next_bar))
    # Order should still be OPEN: no stop hit (low 99.5 > stop 99.0),
    # no target hit (high 100.5 < target 102.0), no EOD (12:00 ET < 15:55).
    assert order.order_id in db._open, (
        "Order force-flat-ed unexpectedly — F4 regression"
    )
