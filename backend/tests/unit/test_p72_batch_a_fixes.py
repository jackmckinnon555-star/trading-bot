"""P.72 audit batch-A regression tests — confirmed HIGH backend fixes.

Covers the reachable, real-money fixes from the wave-1 finder sweep:
  #2 paper.handle_fill entry-path status guard (fill for a CANCELED row).
  #4 patch_applier captures the revert baseline once per file (2 hunks/file).
  #3 aggregator 1Min->5Min live-bar aggregation (WS bars reach the ring).
  #13 alpaca vwap/trade_count None guard (bar not dropped on sparse trades).

(#5 breaker-rewire + #6 cli single-instance are covered by
test_soft_restart_parity.py extension + test_cli_windowed_streams.py-style
harness respectively; #1 engine_state drift heal is in batch B.)
"""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.market_data.models import Bar
from app.modules.risk.sizing import OrderPlan


# ─────────────────────── #2 paper entry-path status guard ───────────────────────


class _SubmitAlpaca:
    def __init__(self, order_id):
        self._id = order_id

    async def submit_bracket(self, req):
        return SimpleNamespace(id=self._id, legs=[])

    # P.90 A3 — PAPER submits pass through the paper-ceilings gate,
    # which fail-safes (blocks) on a broken account read.
    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)


def _plan(symbol="AAPL", side="BUY"):
    return OrderPlan(
        symbol=symbol, side=side, qty=10, entry_price=100.0,
        stop_price=98.0, target_price=104.0, stop_limit_price=97.9,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


@pytest.mark.asyncio
async def test_entry_fill_for_canceled_row_is_dropped_not_resurrected(db):
    """A resting marketable-limit entry that the Reconciler already CANCELED
    (NEVER_FILLED) must NOT be resurrected to sm_state=ENTERED by a delayed
    entry fill — that would leave status=CANCELED/sm_state=ENTERED with an
    unmanaged position + NULL pnl."""
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_SubmitAlpaca("ord-1"), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan(), signal_score=0.7, signal_tags=["t"])
    tid = res.trade_id
    # Reconciler cancels the never-filled resting order.
    await trades.update_fields(tid, status="CANCELED", sm_state="CANCELED",
                               reason="NEVER_FILLED")
    # The resting limit LATER fills at the broker → handle_fill (entry side).
    from app.modules.market_data.models import Fill
    fill = Fill(order_id="ord-1", client_order_id="", symbol="AAPL",
                side="BUY", qty=10, price=100.5, ts=datetime.now(UTC),
                leg="entry")
    await ex.handle_fill(fill, signal_price=100.0)

    t = await trades.get(tid)
    assert t.status == "CANCELED"          # not resurrected
    assert t.sm_state == "CANCELED"        # NOT flipped to ENTERED
    assert t.entry_price == 100.0          # NOT overwritten by fill price


@pytest.mark.asyncio
async def test_entry_fill_for_open_row_still_marks_entered(db):
    """Regression guard: a genuine entry fill for an OPEN row still works."""
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_SubmitAlpaca("ord-2"), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan(), signal_score=0.7, signal_tags=["t"])
    from app.modules.market_data.models import Fill
    fill = Fill(order_id="ord-2", client_order_id="", symbol="AAPL",
                side="BUY", qty=10, price=100.2, ts=datetime.now(UTC),
                leg="entry")
    await ex.handle_fill(fill, signal_price=100.0)
    t = await trades.get(res.trade_id)
    assert t.status == "OPEN"
    assert t.sm_state == "ENTERED"
    assert t.entry_price == pytest.approx(100.2)


# ─────────────────────── #4 patch_applier rollback baseline ───────────────────────


def test_two_hunks_same_file_revert_restores_true_preimage(monkeypatch, tmp_path):
    from app.modules.support_agent import file_reader, patch_applier
    from app.modules.support_agent.schema import HunkSpec

    monkeypatch.setattr(file_reader, "_project_root", lambda: tmp_path)
    monkeypatch.setattr(patch_applier, "_project_root", lambda: tmp_path)
    src = tmp_path / "backend" / "app" / "modules" / "strategies"
    src.mkdir(parents=True)
    target = src / "demo.py"
    target.write_bytes(b"l1\nl2\nl3\nl4\n")  # exact bytes (no CRLF translation)
    before = target.read_bytes()

    rel = "backend/app/modules/strategies/demo.py"
    h1 = HunkSpec(file_path=rel, unified_diff="@@ -1,1 +1,1 @@\n-l1\n+X1\n",
                  line_count=1, rationale="t")
    h2 = HunkSpec(file_path=rel, unified_diff="@@ -3,1 +3,1 @@\n-l3\n+X3\n",
                  line_count=1, rationale="t")
    result = patch_applier.apply([h1, h2])
    assert result.all_applied is True
    # Both hunks applied (line-ending-agnostic — patch_applier writes via
    # write_text, which is CRLF on Windows; not what this test pins).
    applied = target.read_text(encoding="utf-8")
    assert applied.splitlines() == ["X1", "l2", "X3", "l4"]
    # THE fix: the revert baseline is the TRUE pre-patch bytes, not the
    # half-applied intermediate the 2nd hunk read.
    assert result.originals[rel] == before
    assert patch_applier.revert(result) is True
    assert target.read_bytes() == before


# ─────────────────────── #3 + #13 aggregator 1Min->5Min ───────────────────────


def _md():
    """Build a MarketData with a stub AlpacaClient (only on_bar needed)."""
    from app.modules.market_data.aggregator import MarketData

    class _StubAlpaca:
        def on_bar(self, fn): self._bar_cb = fn
        def on_fill(self, fn): pass
    md = MarketData.__new__(MarketData)
    # Minimal init: only the fields _on_live_bar / rings / atr touch.
    from app.modules.market_data.ring import RingBufferStore
    from collections import defaultdict
    from app.modules.risk.atr import WilderATR
    md.rings = RingBufferStore()
    md._atr14 = defaultdict(lambda: WilderATR(14))
    md._live_5m_agg = {}
    return md


def _bar1m(minute, o, h, l, c, v, vwap=None):
    return Bar(symbol="AAPL", timeframe="1Min",
               ts=datetime(2026, 7, 2, 14, minute, 0, tzinfo=UTC),
               open=o, high=h, low=l, close=c, volume=v, vwap=vwap)


@pytest.mark.asyncio
async def test_1m_bars_aggregate_into_a_5m_ring_bar():
    md = _md()
    # Five 1-min bars in the 14:30 bucket, then the first of the next bucket
    # (14:35) which triggers the 14:30 bar to close + push.
    await md._on_live_bar(_bar1m(30, 100, 101, 99, 100.5, 1000, vwap=100.2))
    await md._on_live_bar(_bar1m(31, 100.5, 102, 100, 101, 1200, vwap=101.0))
    await md._on_live_bar(_bar1m(32, 101, 101.5, 100.5, 101.2, 800, vwap=101.1))
    await md._on_live_bar(_bar1m(33, 101.2, 103, 101, 102.5, 1500, vwap=102.0))
    await md._on_live_bar(_bar1m(34, 102.5, 102.8, 102, 102.3, 900, vwap=102.4))
    # Nothing pushed yet (bucket still open).
    assert md.rings.get("AAPL").closes("5Min") == []
    # First bar of the next bucket closes the 14:30 bar.
    await md._on_live_bar(_bar1m(35, 102.3, 102.9, 102.1, 102.7, 500, vwap=102.5))
    closes = md.rings.get("AAPL").closes("5Min")
    assert closes == [pytest.approx(102.3)]  # last close of the 14:30 bucket
    # Full OHLCV correctness on the aggregated bar.
    last = md.rings.get("AAPL").last("5Min")
    assert last.ts == datetime(2026, 7, 2, 14, 30, 0, tzinfo=UTC)
    assert last.open == pytest.approx(100.0)      # first 1m open
    assert last.high == pytest.approx(103.0)      # max across the bucket
    assert last.low == pytest.approx(99.0)        # min across the bucket
    assert last.close == pytest.approx(102.3)     # last 1m close
    assert last.volume == pytest.approx(5400)     # sum 1000+1200+800+1500+900
    assert last.vwap is not None                  # all 1m vwaps present


@pytest.mark.asyncio
async def test_direct_5m_bar_still_pushes_unchanged():
    md = _md()
    b = Bar(symbol="AAPL", timeframe="5Min",
            ts=datetime(2026, 7, 2, 14, 30, 0, tzinfo=UTC),
            open=100, high=102, low=99, close=101, volume=5000, vwap=101.0)
    await md._on_live_bar(b)
    assert md.rings.get("AAPL").closes("5Min") == [pytest.approx(101.0)]


@pytest.mark.asyncio
async def test_missing_vwap_in_a_1m_bar_yields_none_vwap_not_crash():
    md = _md()
    await md._on_live_bar(_bar1m(30, 100, 101, 99, 100.5, 1000, vwap=None))
    await md._on_live_bar(_bar1m(31, 100.5, 102, 100, 101, 1200, vwap=101.0))
    # Close the bucket.
    await md._on_live_bar(_bar1m(35, 101, 101, 101, 101, 100, vwap=101.0))
    # Did not crash; a 5m bar landed.
    assert md.rings.get("AAPL").closes("5Min") == [pytest.approx(101.0)]
