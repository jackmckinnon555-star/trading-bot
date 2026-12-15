"""P.60.F / P.91 — LIVE terminal ceilings/equity/bracket gate at submit.

The fully-built `live_pre_flight` / `check_live_ceilings` gate had ZERO
callers (P.60.F wired it). P.91 (Batch 3) made the caps EQUITY-RELATIVE and
operator-editable, scoped the concurrent count to THIS install's own book,
added the venue assertion + account-blocked + PDT-headroom gates, and
threads the plan's intraday/multi-day horizon into the PDT check.

These tests pin `PaperExecutor._live_ceilings_block` + that it only runs for
LIVE (PAPER/DEMO are completely unaffected).
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.executor.paper import PaperExecutor
from app.modules.risk.live_ceilings import LiveCeilingConfig
from tests.unit._live_lock_fakes import OpenLiveLock


def _plan(*, qty=100, entry=10.0, stop=9.5, max_hold=3600):
    return SimpleNamespace(
        symbol="AAPL", side="BUY", qty=qty, entry_price=entry,
        stop_price=stop, target_price=entry * 1.1, stop_limit_price=stop * 0.99,
        # persist-path fields (only read once a submit actually proceeds)
        price_tier="MID", atr_stop_mult=1.5, atr_target_mult=3.0,
        max_hold_seconds=max_hold,
    )


def _account(equity=100_000.0, **kw):
    base = dict(
        equity=equity, trading_blocked=False, account_blocked=False,
        pattern_day_trader=False, daytrade_count=None, status="ACTIVE",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _executor(*, mode="LIVE", equity=100_000.0, positions=None,
              account_raises=False, own_open=None, venue=None, account=None,
              live_ceilings=None, audit_logger=None):
    alpaca = MagicMock()
    # P.91 — the LIVE gate asserts a live-venue broker FIRST; the PAPER
    # mirror refuses a live-venue broker. Default matches the mode.
    alpaca.venue = venue if venue is not None else ("live" if mode == "LIVE" else "paper")
    if account_raises:
        alpaca.get_account = AsyncMock(side_effect=RuntimeError("broker down"))
    else:
        alpaca.get_account = AsyncMock(
            return_value=account if account is not None else _account(equity)
        )
    # P.100 review C23 — a LIVE entry needs a fresh quote that prices it inside
    # the slippage the gate assumed (a market fallback is refused), as production has.
    from tests.unit._live_executor_harness import fresh_quote

    alpaca.get_quote = AsyncMock(return_value=fresh_quote("AAPL", 10.0))
    alpaca.list_positions = AsyncMock(return_value=positions or [])
    alpaca.submit_bracket = AsyncMock(
        side_effect=RuntimeError("stop before broker call")
    )
    trades = MagicMock()
    # P.91 — the concurrent count is the install's OWN book, not the raw
    # broker position list.
    trades.list_open = AsyncMock(return_value=list(own_open or []))
    trades.count_same_day_round_trips = AsyncMock(return_value=0)
    # P.91 — every LIVE submit first passes the six-gate LiveTradingLock;
    # these tests pin the CEILINGS gate, so inject an all-passing lock.
    return PaperExecutor(
        alpaca=alpaca, trades=trades, slippage=MagicMock(), mode=mode,
        live_lock=OpenLiveLock(), live_ceilings=live_ceilings,
        audit_logger=audit_logger,
    )


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))


# ───────────────────────── P.60.F contract (re-pinned) ─────────────────────────


@pytest.mark.asyncio
async def test_block_oversized_position():
    ex = _executor()
    # qty 1000 × $10 = $10,000 > 5% × $100k = $5,000 max position value
    failed = await ex._live_ceilings_block(_plan(qty=1000))
    assert failed is not None
    assert any("position_value" in f for f in failed)


@pytest.mark.asyncio
async def test_block_too_many_open_positions():
    # P.91 — own-book count: 3 OPEN rows in trades ≥ cap 3
    ex = _executor(own_open=[object(), object(), object()])
    failed = await ex._live_ceilings_block(_plan())
    assert failed is not None
    assert any("concurrent" in f for f in failed)


@pytest.mark.asyncio
async def test_block_excess_per_trade_risk():
    ex = _executor()
    # risk = 200 × (10 − 3) = $1,400 > 1% × $100k = $1,000 daily $-risk cap
    # (position $2,000 stays under the $5,000 per-position cap)
    failed = await ex._live_ceilings_block(_plan(qty=200, entry=10.0, stop=3.0))
    assert failed is not None
    assert any("daily_dollar_risk" in f for f in failed)


@pytest.mark.asyncio
async def test_block_degenerate_bracket():
    ex = _executor()
    failed = await ex._live_ceilings_block(_plan(entry=10.0, stop=10.0))
    assert failed == ["bracket:stop_too_close($0.0000)"]


@pytest.mark.asyncio
async def test_block_dead_account_fails_safe():
    ex = _executor(account_raises=True)
    failed = await ex._live_ceilings_block(_plan())
    assert failed is not None and "account_read_failed" in failed[0]


@pytest.mark.asyncio
async def test_block_zero_equity():
    ex = _executor(equity=0.0)
    failed = await ex._live_ceilings_block(_plan())
    assert failed == ["equity:zero_or_negative"]


@pytest.mark.asyncio
async def test_positions_read_failed_fails_safe():
    """p41.9.1 — a list_positions broker error must BLOCK (the margin ratio
    is a hard cap), not optimistically assume an empty book."""
    ex = _executor()
    ex.alpaca.list_positions = AsyncMock(side_effect=RuntimeError("ws down"))
    failed = await ex._live_ceilings_block(_plan())
    assert failed is not None and "positions_read_failed" in failed[0]


@pytest.mark.asyncio
async def test_own_book_read_failed_fails_safe():
    """P.91 — the own-book count is a hard cap input too: an unreadable
    trades table blocks."""
    ex = _executor()
    ex.trades.list_open = AsyncMock(side_effect=RuntimeError("db locked"))
    failed = await ex._live_ceilings_block(_plan())
    assert failed is not None and "own_book_read_failed" in failed[0]


@pytest.mark.asyncio
async def test_daily_trade_count_cap_blocks():
    """p41.9.1 — the max_trades_per_day ceiling is functional (was dead — the
    gate hardcoded trades_today=0)."""
    ex = _executor()
    ex._roll_live_day()  # stamp today so the in-method roll is a no-op
    ex._live_trades_today = 10  # already at the cap
    failed = await ex._live_ceilings_block(_plan())
    assert failed is not None and any("trades_today" in f for f in failed)


# ───────────────── P.62 — margin backstop + in-tick pending count ─────────────


@pytest.mark.asyncio
async def test_block_margin_breach():
    """P.62 — aggregate exposure-ratio breach blocks even when each per-position
    cap is fine. Equity $10k, existing book $38k, new $1k → ratio 3.9 < 4.0
    passes; bump the new position so total/equity > 4.0."""
    positions = [SimpleNamespace(market_value=38_000.0)]
    ex = _executor(equity=10_000.0, positions=positions)
    # new position $4,000 (qty 400 × $10) → (38k + 4k)/10k = 4.2 > 4.0
    failed = await ex._live_ceilings_block(_plan(qty=400, entry=10.0, stop=9.5))
    assert failed is not None and any("margin" in f for f in failed)


@pytest.mark.asyncio
async def test_margin_passes_under_ratio():
    positions = [SimpleNamespace(market_value=5_000.0)]
    ex = _executor(equity=100_000.0, positions=positions)
    # tiny book + small new position → ratio well under 4.0; not blocked by margin
    failed = await ex._live_ceilings_block(_plan(qty=100, entry=10.0, stop=9.5))
    assert failed is None  # passes all gates


@pytest.mark.asyncio
async def test_pending_opens_count_within_tick():
    """P.62 — a same-tick pending open is folded into the concurrent count, so
    proposals that haven't filled yet can't collectively breach the cap."""
    ex = _executor(own_open=[object(), object()])  # 2 own rows, cap is 3
    # Without the fold-in this would pass (2 < 3). One pending open this tick:
    ex._live_pending_opens = 1  # effective = 2 + 1 = 3 ≥ cap
    failed = await ex._live_ceilings_block(_plan())
    assert failed is not None and any("concurrent" in f for f in failed)


@pytest.mark.asyncio
async def test_reset_tick_pending_clears():
    ex = _executor()
    ex._live_pending_opens = 3
    ex._live_pending_value = 9_999.0  # P.62.E2
    ex.reset_tick_pending()
    assert ex._live_pending_opens == 0
    assert ex._live_pending_value == 0.0  # P.62.E2 — value cleared too


@pytest.mark.asyncio
async def test_margin_folds_same_tick_pending_value():
    """P.62.E2 — the margin (exposure-ratio) check folds in same-tick pending
    NOTIONAL, not just the filled-only broker book; otherwise N same-tick LIVE
    proposals each under the per-position cap collectively breach the ratio."""
    ex = _executor(equity=10_000.0, positions=[])  # empty filled book
    ex._live_pending_value = 38_000.0  # already committed this tick
    # new $4,000 (qty 400 × $10) → (0 + 38k + 4k)/10k = 4.2 > 4.0
    failed = await ex._live_ceilings_block(_plan(qty=400, entry=10.0, stop=9.5))
    assert failed is not None and any("margin" in f for f in failed)


@pytest.mark.asyncio
async def test_margin_passes_when_pending_value_small():
    ex = _executor(equity=100_000.0, positions=[])
    ex._live_pending_value = 5_000.0
    failed = await ex._live_ceilings_block(_plan(qty=100, entry=10.0, stop=9.5))
    assert failed is None


@pytest.mark.asyncio
async def test_daily_dollar_risk_cap_accumulates():
    """p41.9.1 — the max_daily_dollar_risk ceiling sees accumulated risk: a
    single $50-risk order passes, but not once today's total is near the cap
    (1% × $100k = $1,000)."""
    ex = _executor()
    ex._roll_live_day()
    ex._live_risk_today = 980.0  # $980 already at risk today
    # proposed risk = 100 × (10 − 9.5) = $50 → 980 + 50 = $1,030 > $1,000
    failed = await ex._live_ceilings_block(_plan())
    assert failed is not None and any("daily_dollar_risk" in f for f in failed)


@pytest.mark.asyncio
async def test_live_submit_increments_daily_aggregates():
    """p41.9.1 — a successful LIVE submit counts toward today's aggregates so
    the NEXT submit's daily ceilings see the running total."""
    ex = _executor()
    ex.alpaca.submit_bracket = AsyncMock(
        return_value=SimpleNamespace(id="o1", legs=[])
    )
    # The aggregates increment right after a successful broker submit, before
    # persist. Mock insert so the persist path is a clean no-op.
    ex.trades.insert = AsyncMock(return_value=1)
    await ex.submit(_plan(qty=100, entry=10.0, stop=9.5),
                    signal_score=1.0, signal_tags=[])
    assert ex._live_trades_today == 1
    # P.100 C7 — booked at the worst entry the broker can pay (the order
    # goes out as a marketable limit), then trued up to the real fill.
    from app.modules.executor.paper import PaperExecutor as _PE

    _worst = _PE.worst_case_entry("BUY", 10.0)
    assert ex._live_risk_today == pytest.approx(100 * (_worst - 9.5))
    await ex._true_up_live_risk(next(iter(ex._live_risk_booked)), 10.0)
    assert ex._live_risk_today == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_within_caps_allows():
    ex = _executor()
    # qty 100 × $10 = $1,000 ≤ $5,000; risk $50 ≤ $1,000; 0 open.
    assert await ex._live_ceilings_block(_plan()) is None


@pytest.mark.asyncio
async def test_live_submit_blocks_oversized_before_broker():
    ex = _executor()
    res = await ex.submit(_plan(qty=1000), signal_score=1.0, signal_tags=[])
    assert res is None
    ex.alpaca.submit_bracket.assert_not_called()  # blocked pre-flight
    assert ex.last_block_reasons and ex.last_block_reasons[0].startswith("live_ceiling:")


@pytest.mark.asyncio
async def test_paper_submit_skips_live_ceilings():
    """PAPER never runs the LIVE ceilings path. (P.90 A3: PAPER now has its
    OWN paper-ceilings gate which reads the account, so get_account IS
    called — the pinned contract is that the LIVE gate stays un-invoked.)"""
    ex = _executor(mode="PAPER", equity=10_000_000.0)
    live_gate = AsyncMock(return_value=None)
    ex._live_ceilings_block = live_gate
    # submit_bracket raises → submit returns None; the point is the LIVE
    # ceilings gate was never invoked in PAPER.
    await ex.submit(_plan(qty=1000), signal_score=1.0, signal_tags=[])
    live_gate.assert_not_called()
    ex.alpaca.get_account.assert_called()  # the PAPER gate ran instead


def test_custom_ceilings_injected():
    ex = _executor()
    assert isinstance(ex._live_ceilings, LiveCeilingConfig)
    tight = PaperExecutor(
        alpaca=MagicMock(), trades=MagicMock(), slippage=MagicMock(),
        mode="LIVE", live_ceilings=LiveCeilingConfig(max_position_pct=0.001),
    )
    assert tight._live_ceilings.max_position_pct == 0.001
    # The injected object is held by IDENTITY (the operator PUT mutates it
    # in place and the executor must see the edit).
    cfg = LiveCeilingConfig()
    ex2 = _executor(live_ceilings=cfg)
    assert ex2._live_ceilings is cfg


# ─────────────── P.91 — the six-gate lock runs BEFORE the ceilings ───────────


@pytest.mark.asyncio
async def test_live_submit_without_lock_fails_closed():
    """A LIVE executor with NO lock injected refuses every order — never
    'trades because nobody wired the gate'."""
    alpaca = MagicMock()
    alpaca.venue = "live"
    alpaca.submit_bracket = AsyncMock(return_value=SimpleNamespace(id="o", legs=[]))
    ex = PaperExecutor(alpaca=alpaca, trades=MagicMock(), slippage=MagicMock(),
                       mode="LIVE")
    res = await ex.submit(_plan(), signal_score=1.0, signal_tags=[])
    assert res is None
    alpaca.submit_bracket.assert_not_called()
    assert ex.last_block_reasons == ["live_lock_unwired"]


@pytest.mark.asyncio
async def test_live_submit_lock_blockers_are_recorded_and_ceilings_skipped():
    from tests.unit._live_lock_fakes import ClosedLiveLock

    ex = _executor()
    ex._live_lock = ClosedLiveLock(["Armed for today", "No active kill flag"])
    ex._live_ceilings_block = AsyncMock(return_value=None)
    res = await ex.submit(_plan(), signal_score=1.0, signal_tags=[])
    assert res is None
    ex.alpaca.submit_bracket.assert_not_called()
    ex._live_ceilings_block.assert_not_called()  # lock is the FIRST gate
    assert ex.last_block_reasons == [
        "live_lock:Armed for today", "live_lock:No active kill flag",
    ]


@pytest.mark.asyncio
async def test_live_submit_lock_exception_fails_closed():
    from tests.unit._live_lock_fakes import RaisingLiveLock

    ex = _executor()
    ex._live_lock = RaisingLiveLock()
    res = await ex.submit(_plan(), signal_score=1.0, signal_tags=[])
    assert res is None
    ex.alpaca.submit_bracket.assert_not_called()
    assert ex.last_block_reasons == ["live_lock:live_lock_error(RuntimeError)"]


@pytest.mark.asyncio
async def test_paper_submit_never_consults_live_lock():
    """PAPER/DEMO never touch the lock (it is a real-money gate)."""
    from tests.unit._live_lock_fakes import ClosedLiveLock

    ex = _executor(mode="PAPER", equity=10_000_000.0)
    lock = ClosedLiveLock(["Armed for today"])
    ex._live_lock = lock
    await ex.submit(_plan(qty=10), signal_score=1.0, signal_tags=[])
    assert lock.calls == 0


# ───────────── P.91 Batch 3 — equity-relative caps at two equities ─────────────


@pytest.mark.asyncio
async def test_pct_caps_scale_with_equity():
    """The SAME order passes on a $100k account and fails on a $10k account:
    qty 100 × $10 = $1,000 ≤ 5% × $100k ($5,000) but > 5% × $10k ($500)."""
    ok = _executor(equity=100_000.0)
    assert await ok._live_ceilings_block(_plan(qty=100, entry=10.0, stop=9.9)) is None
    small = _executor(equity=10_000.0)
    failed = await small._live_ceilings_block(_plan(qty=100, entry=10.0, stop=9.9))
    assert failed is not None and any("position_value" in f for f in failed)


@pytest.mark.asyncio
async def test_absolute_cap_binds_as_min_with_pct_cap():
    """An operator-pinned absolute cap ($800) binds below the pct cap
    ($5,000 at $100k) — the MIN wins."""
    cfg = LiveCeilingConfig(max_position_value_abs=800.0)
    ex = _executor(equity=100_000.0, live_ceilings=cfg)
    failed = await ex._live_ceilings_block(_plan(qty=100, entry=10.0, stop=9.9))
    assert failed is not None and any("position_value" in f for f in failed)


@pytest.mark.asyncio
async def test_operator_edit_of_shared_config_is_seen_on_next_submit():
    """PUT /live-limits mutates the shared config IN PLACE; the executor holds
    it by identity so the next gate evaluation uses the new caps."""
    cfg = LiveCeilingConfig()
    ex = _executor(equity=100_000.0, live_ceilings=cfg)
    assert await ex._live_ceilings_block(_plan(qty=100, entry=10.0, stop=9.9)) is None
    cfg.max_position_pct = 0.005  # $500 at $100k
    failed = await ex._live_ceilings_block(_plan(qty=100, entry=10.0, stop=9.9))
    assert failed is not None and any("position_value" in f for f in failed)


# ───────────── P.91 Batch 3 — venue assertion (both directions) ─────────────


@pytest.mark.asyncio
async def test_live_executor_on_paper_venue_is_refused_and_audited():
    """A LIVE executor sitting on a PAPER-venue client refuses EVERY order
    (the 'wrong venue is one flag away' state) + audits LIVE_VENUE_MISMATCH."""
    audit = _Audit()
    ex = _executor(venue="paper", audit_logger=audit)
    failed = await ex._live_ceilings_block(_plan())
    assert failed == ["venue_mismatch(broker=paper)"]
    ex.alpaca.get_account.assert_not_called()  # venue is the FIRST check
    assert [a for a, _ in audit.rows] == ["LIVE_VENUE_MISMATCH"]
    # Rate-limited: a second refusal the same day does NOT re-audit.
    await ex._live_ceilings_block(_plan())
    assert len(audit.rows) == 1


@pytest.mark.asyncio
async def test_live_executor_on_unknown_venue_is_refused():
    """A broker double that declares NO venue (DemoBroker / bare mock) is
    NOT a live-venue client → refused (fail closed)."""
    ex = _executor()
    ex.alpaca = MagicMock()  # no `venue`, `_paper` is a MagicMock (not bool)
    failed = await ex._live_ceilings_block(_plan())
    assert failed is not None and failed[0].startswith("venue_mismatch(broker=None)")


@pytest.mark.asyncio
async def test_live_executor_reads_private_paper_flag_when_no_venue_property():
    ex = _executor()
    alpaca = MagicMock()
    del alpaca.venue  # attribute absent → falls back to `_paper`
    alpaca._paper = False
    alpaca.get_account = AsyncMock(return_value=_account())
    alpaca.list_positions = AsyncMock(return_value=[])
    ex.alpaca = alpaca
    assert await ex._live_ceilings_block(_plan()) is None


@pytest.mark.asyncio
async def test_paper_executor_on_live_venue_is_refused_and_audited():
    """The PAPER mirror: a LIVE-venue (real-money) client under the PAPER
    path is the WORST reachable state → refused + PAPER_VENUE_MISMATCH."""
    audit = _Audit()
    ex = _executor(mode="PAPER", venue="live", audit_logger=audit)
    failed = await ex._paper_ceilings_block(_plan())
    assert failed == ["venue_mismatch(broker=live)"]
    assert [a for a, _ in audit.rows] == ["PAPER_VENUE_MISMATCH"]


@pytest.mark.asyncio
async def test_paper_executor_on_unknown_venue_passes():
    """PAPER tolerates an UNKNOWN venue (the P.77.0 DemoBroker fallback +
    duck-typed doubles) — only a positively-identified live client is refused."""
    ex = _executor(mode="PAPER", equity=1_000_000.0)
    ex.alpaca.venue = None
    ex.trades.list_open = AsyncMock(return_value=[])
    assert await ex._paper_ceilings_block(_plan(qty=10)) is None


# ───────────── P.91 Batch 3 — account blocked (CRITICAL once/day) ─────────────


@pytest.mark.asyncio
async def test_account_blocked_refuses_and_audits_once_per_day():
    audit = _Audit()
    ex = _executor(account=_account(trading_blocked=True), audit_logger=audit)
    assert await ex._live_ceilings_block(_plan()) == ["account_blocked"]
    assert await ex._live_ceilings_block(_plan()) == ["account_blocked"]
    assert [a for a, _ in audit.rows] == ["LIVE_ACCOUNT_BLOCKED"]  # once
    ex2 = _executor(account=_account(account_blocked=True))
    assert await ex2._live_ceilings_block(_plan()) == ["account_blocked"]


# ───────────── P.91 Batch 3 — PDT headroom (sub-$25k margin, intraday) ─────────


@pytest.mark.asyncio
async def test_pdt_broker_count_blocks_intraday_under_25k():
    """The broker's own daytrade_count is authoritative: 3 → no headroom."""
    audit = _Audit()
    ex = _executor(equity=20_000.0, account=_account(20_000.0, daytrade_count=3),
                   audit_logger=audit)
    failed = await ex._live_ceilings_block(_plan(qty=10, max_hold=3600), intraday=True)
    assert failed is not None and failed[0].startswith(
        "pdt:no_headroom(count=3,pending=0,src=broker)"
    )
    assert [a for a, _ in audit.rows] == ["LIVE_PDT_HEADROOM_BLOCKED"]
    ex.trades.count_same_day_round_trips.assert_not_called()  # broker wins


def _open_row(*, hours_ago: float | None = None, at_et_hour: int | None = None,
              at_et_minute: int = 0, max_hold: int | None,
              source: str = "LIVE"):
    """An own OPEN row, stored as naive UTC (the storage convention).

    `hours_ago` is relative to now; `at_et_hour`/`at_et_minute` pin a
    wall-clock time on TODAY's ET date. The pinned form is what the
    "entered today, horizon ends by the close" assertions need: with a
    relative offset the row's horizon lands after 16:00 ET whenever the
    suite runs late in the day, so the same input flips the expected
    verdict purely on wall-clock — the P.91 Batch 3 flake this replaces.
    """
    from datetime import UTC, datetime, timedelta
    from zoneinfo import ZoneInfo

    if at_et_hour is not None:
        et = ZoneInfo("America/New_York")
        entry = datetime.now(et).replace(
            hour=at_et_hour, minute=at_et_minute, second=0, microsecond=0
        )
    else:
        assert hours_ago is not None, "pass hours_ago or at_et_hour"
        entry = datetime.now(UTC) - timedelta(hours=hours_ago)
    return SimpleNamespace(
        entry_time=entry.astimezone(UTC).replace(tzinfo=None),
        max_hold_seconds=max_hold, source=source, qty=1, entry_price=1.0,
    )


@pytest.mark.asyncio
async def test_pdt_counts_own_open_intraday_rows_as_pending_day_trades():
    """Review C3 — count=2 at the broker + ONE own OPEN intraday row entered
    today (its round trip will close today → a 3rd day trade the broker
    hasn't counted yet) → the next intraday entry has NO headroom. Without
    this the gate lets a 3rd AND 4th intraday entry through."""
    ex = _executor(
        equity=20_000.0, account=_account(20_000.0, daytrade_count=2),
        # entered 09:35 ET today, 30-min horizon -> closes 10:05 ET, well
        # inside today's session whatever time the suite runs.
        own_open=[_open_row(at_et_hour=9, at_et_minute=35, max_hold=1800)],
    )
    failed = await ex._live_ceilings_block(_plan(qty=10), intraday=True)
    assert failed is not None
    assert failed[0] == "pdt:no_headroom(count=2,pending=1,src=broker)"


@pytest.mark.asyncio
async def test_pdt_multi_day_open_row_is_not_a_pending_day_trade():
    """A row entered today with a 7-day horizon closes on a later day — not
    a pending day trade, so count=2 keeps 1 slot of headroom."""
    ex = _executor(
        equity=20_000.0, account=_account(20_000.0, daytrade_count=2),
        own_open=[
            _open_row(at_et_hour=9, at_et_minute=35, max_hold=7 * 86400)
        ],
    )
    assert await ex._live_ceilings_block(_plan(qty=10), intraday=True) is None


@pytest.mark.asyncio
async def test_pdt_yesterdays_open_row_is_not_a_pending_day_trade():
    ex = _executor(
        equity=20_000.0, account=_account(20_000.0, daytrade_count=2),
        own_open=[_open_row(hours_ago=30.0, max_hold=None)],
    )
    assert await ex._live_ceilings_block(_plan(qty=10), intraday=True) is None


@pytest.mark.asyncio
async def test_pdt_pending_read_failure_fails_closed():
    """A book-read failure while counting pending day trades cannot prove
    headroom → block (a missed entry is the cheap error)."""
    ex = _executor(equity=20_000.0, account=_account(20_000.0, daytrade_count=0))
    ex.trades.list_open = AsyncMock(side_effect=RuntimeError("db locked"))
    failed = await ex._live_ceilings_block(_plan(qty=10), intraday=True)
    assert failed is not None
    # the own-book count read comes first in the gate order → its failure wins
    assert failed[0].startswith(("own_book_read_failed", "pdt:pending_unavailable("))


@pytest.mark.asyncio
async def test_pdt_audit_rate_limit_uses_monotonic_sentinel():
    """Review C2 — the once/15-min PDT audit gate must NOT compare against a
    0.0 default (a fresh executor whose monotonic clock is < 900 s since
    process start would suppress the very first audit)."""
    audit = _Audit()
    ex = _executor(equity=20_000.0, account=_account(20_000.0, daytrade_count=3),
                   audit_logger=audit)
    assert getattr(ex, "_pdt_audit_monotonic", "missing") is None  # sentinel, not 0.0
    # (No clock monkeypatch — a process-global time.monotonic patch is the
    # P.52 hazard. The real clock proves the same thing: the FIRST block
    # fires regardless of process age, the second within seconds does not.)
    await ex._live_ceilings_block(_plan(qty=10), intraday=True)
    assert [a for a, _ in audit.rows] == ["LIVE_PDT_HEADROOM_BLOCKED"]  # fired
    assert ex._pdt_audit_monotonic is not None
    await ex._live_ceilings_block(_plan(qty=10), intraday=True)
    assert len(audit.rows) == 1  # rate-limited within 15 min


@pytest.mark.asyncio
async def test_pdt_broker_count_with_headroom_passes():
    ex = _executor(equity=20_000.0, account=_account(20_000.0, daytrade_count=2))
    assert await ex._live_ceilings_block(_plan(qty=10), intraday=True) is None


@pytest.mark.asyncio
async def test_pdt_falls_back_to_own_book_round_trips_when_broker_count_missing():
    ex = _executor(equity=20_000.0, account=_account(20_000.0, daytrade_count=None))
    ex.trades.count_same_day_round_trips = AsyncMock(return_value=3)
    failed = await ex._live_ceilings_block(_plan(qty=10), intraday=True)
    assert failed is not None and "src=own_book" in failed[0]
    ex.trades.count_same_day_round_trips.assert_awaited_once()
    kw = ex.trades.count_same_day_round_trips.await_args.kwargs
    assert kw == {"days": 5, "source": "LIVE"}


@pytest.mark.asyncio
async def test_pdt_count_unavailable_fails_closed():
    ex = _executor(equity=20_000.0, account=_account(20_000.0, daytrade_count=None))
    ex.trades.count_same_day_round_trips = AsyncMock(side_effect=RuntimeError("db"))
    failed = await ex._live_ceilings_block(_plan(qty=10), intraday=True)
    assert failed is not None and failed[0].startswith("pdt:count_unavailable(")


@pytest.mark.asyncio
async def test_pdt_exempt_at_or_above_25k():
    ex = _executor(equity=25_000.0, account=_account(25_000.0, daytrade_count=3))
    assert await ex._live_ceilings_block(_plan(qty=10), intraday=True) is None


@pytest.mark.asyncio
async def test_pdt_exempt_for_multi_day_plans():
    """A plan whose horizon crosses the close (GTC legs) is NOT a day trade
    by design — the same `_horizon_crosses_close` signal that picks the TIF."""
    ex = _executor(equity=20_000.0, account=_account(20_000.0, daytrade_count=3))
    assert await ex._live_ceilings_block(_plan(qty=10), intraday=False) is None


@pytest.mark.asyncio
async def test_pdt_toggle_off_skips_the_check():
    cfg = LiveCeilingConfig(pdt_rule_active=False)
    ex = _executor(equity=20_000.0, account=_account(20_000.0, daytrade_count=3),
                   live_ceilings=cfg)
    assert await ex._live_ceilings_block(_plan(qty=10), intraday=True) is None


@pytest.mark.asyncio
async def test_pdt_flagged_account_under_25k_blocks_intraday():
    ex = _executor(equity=20_000.0,
                   account=_account(20_000.0, pattern_day_trader=True, daytrade_count=0))
    failed = await ex._live_ceilings_block(_plan(qty=10), intraday=True)
    assert failed == ["pdt:flagged_under_25k"]


@pytest.mark.asyncio
async def test_submit_threads_intraday_from_the_plan_horizon():
    """`submit()` classifies the horizon ONCE and passes `intraday=` to the
    gate — a multi-day plan on a sub-$25k account with 3 day trades still
    submits; an intraday one is refused. (The real classifier is wall-clock
    dependent — an off-hours entry "trivially crosses the close" — so pin
    it: horizons ≤ 6h are intraday, longer ones cross.)"""
    def _pinned(max_hold_seconds, **_kw):
        return int(max_hold_seconds or 0) > 6 * 3600

    ex = _executor(equity=20_000.0, account=_account(20_000.0, daytrade_count=3))
    ex._horizon_crosses_close = _pinned  # instance attr shadows the staticmethod
    ex.alpaca.submit_bracket = AsyncMock(return_value=SimpleNamespace(id="o1", legs=[]))
    ex.trades.insert = AsyncMock(return_value=1)
    # multi-day (7 days) → intraday=False → PDT exempt → submits
    res = await ex.submit(_plan(qty=10, max_hold=7 * 86400), signal_score=1.0, signal_tags=[])
    assert res is not None
    # intraday (1h) → PDT check → refused
    ex2 = _executor(equity=20_000.0, account=_account(20_000.0, daytrade_count=3))
    ex2._horizon_crosses_close = _pinned
    ex2.alpaca.submit_bracket = AsyncMock(return_value=SimpleNamespace(id="o1", legs=[]))
    res2 = await ex2.submit(_plan(qty=10, max_hold=3600), signal_score=1.0, signal_tags=[])
    assert res2 is None
    ex2.alpaca.submit_bracket.assert_not_called()
    assert ex2.last_block_reasons and "pdt:" in ex2.last_block_reasons[0]


# ───────────── P.91 review C1 — no double-count of persisted same-tick submits ─────────────


@pytest.mark.asyncio
async def test_three_same_tick_live_submits_fill_cap_3_exactly():
    """Review C1 — every successful submit persists an OPEN row that
    `trades.list_open()` returns, so the concurrent count already includes
    it; the executor must NOT ALSO bump `_live_pending_opens` (that
    double-counted the 2nd submit and refused the 3rd at "2 open" with a
    false `concurrent(4>=3)` audit). With cap 3: three same-tick LIVE
    submits succeed, the FOURTH is refused."""
    ex = _executor(equity=100_000.0)
    book: list = []
    ex.trades.list_open = AsyncMock(side_effect=lambda **_kw: list(book))

    async def _insert(payload):
        book.append(SimpleNamespace(**payload))
        return len(book)

    ex.trades.insert = AsyncMock(side_effect=_insert)
    ex.alpaca.submit_bracket = AsyncMock(
        side_effect=lambda *_a, **_kw: SimpleNamespace(id=f"o{len(book)+1}", legs=[])
    )
    ex._horizon_crosses_close = lambda *_a, **_k: True  # multi-day → PDT exempt
    for i in range(3):
        res = await ex.submit(_plan(qty=10, max_hold=7 * 86400), signal_score=1.0,
                              signal_tags=[])
        assert res is not None, f"submit #{i + 1} refused: {ex.last_block_reasons}"
    assert ex._live_pending_opens == 0  # persisted submits are NOT pending
    assert len(book) == 3
    res4 = await ex.submit(_plan(qty=10, max_hold=7 * 86400), signal_score=1.0,
                           signal_tags=[])
    assert res4 is None
    assert any("concurrent" in r for r in (ex.last_block_reasons or []))


@pytest.mark.asyncio
async def test_persist_failed_submit_counts_as_untracked_pending_open():
    """Review C1 — the broker accepted the order but the OPEN row failed to
    persist. It is invisible to `list_open()` until the reconciler adopts
    it, so it must count toward the concurrent cap (and PDT pending).

    P.91 Batch 5 — DELIBERATE contract change. This test previously asserted
    the counters were zeroed by `reset_tick_pending()`, i.e. that the guard
    lasted exactly one ~5s tick while the position stayed real at the broker
    for the ~30s until the reconciler adopted it (longer if a pass failed).
    The record is now DURABLE and survives the tick reset; only EVIDENCE
    clears it. `_live_pending_value` (the genuine same-tick margin base) is
    still reset per tick — that part was always correct."""
    ex = _executor(equity=100_000.0)
    ex.alpaca.submit_bracket = AsyncMock(return_value=SimpleNamespace(id="o1", legs=[]))
    ex.trades.insert = AsyncMock(side_effect=RuntimeError("db locked"))
    ex._horizon_crosses_close = lambda *_a, **_k: True
    res = await ex.submit(_plan(qty=10, entry=10.0, max_hold=7 * 86400),
                          signal_score=1.0, signal_tags=[])
    assert res is None  # persist failed → None (order at broker; reconciler adopts)
    assert ex._live_pending_opens == 1
    assert ex._untracked_pending_value == pytest.approx(100.0)  # 10 × $10
    assert ex._live_pending_value == pytest.approx(100.0)  # margin base too

    ex.reset_tick_pending()
    # The same-tick margin base clears; the untracked position does NOT.
    assert ex._live_pending_value == 0.0
    assert ex._live_pending_opens == 1
    assert ex._untracked_pending_value == pytest.approx(100.0)

    # Evidence clears it: the reconciler adopted the order, so a book row
    # now carries its broker id and the gate stops double-counting.
    ex._prune_untracked([SimpleNamespace(alpaca_order_id="o1")])
    assert ex._live_pending_opens == 0
    assert ex._untracked_pending_value == 0.0


@pytest.mark.asyncio
async def test_untracked_order_expires_so_a_rejection_cannot_starve_entries():
    """P.91 Batch 5 — durability must not become a permanent block. If no
    book row ever appears (the broker order was rejected/never filled), the
    entry ages out instead of counting against the caps forever."""
    ex = _executor(equity=100_000.0)
    ex._note_untracked_order("o9", "AAPL", 100.0)
    assert ex._live_pending_opens == 1
    # Age the record past the TTL without touching the wall clock.
    ex._untracked_orders["o9"]["at"] -= ex.UNTRACKED_TTL_S + 1.0
    ex._prune_untracked([])
    assert ex._live_pending_opens == 0
    assert ex._untracked_pending_value == 0.0


@pytest.mark.asyncio
async def test_untracked_prune_survives_bad_rows():
    """A malformed row must never break an entry gate."""
    ex = _executor(equity=100_000.0)
    ex._note_untracked_order("o9", "AAPL", 100.0)
    ex._prune_untracked(None)
    ex._prune_untracked([object()])
    assert ex._live_pending_opens == 1  # nothing proved it adopted
