"""P.86 — "trades outside trading hours" fixes.

Three independent pins:
  1. API serializers stamp the true UTC offset on naive DB datetimes
     (a suffix-less ISO is parsed as LOCAL time by JS `new Date()` —
     the root of the operator's "after-hours trades" report).
  2. The BaselineRunner's new RTH entry gate: entries only inside
     9:30–16:00 ET when rth_only=True; broker bookkeeping (exits /
     mark-to-market) still ticks off-hours; DEMO/default ungated.
  3. Report equity-curve labels render in the machine's LOCAL time
     (P.87 flipped the display convention from ET to PC-local).
"""
from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

# ─────────────── 1. serializers stamp the UTC offset ───────────────


def test_tradeout_serializes_naive_datetimes_as_utc():
    from app.api.trades import TradeOut

    out = TradeOut(
        id=1, symbol="AAPL", side="BUY",
        entry_time=datetime(2026, 8, 10, 19, 55),   # naive UTC in the DB
        entry_price=200.0, exit_time=None, exit_price=None,
        qty=10, pnl=None, pnl_pct=None, reason=None, status="OPEN",
    )
    d = out.model_dump(mode="json")
    assert d["entry_time"].endswith("+00:00")
    assert d["entry_time"].startswith("2026-08-10T19:55")
    assert d["exit_time"] is None


def test_audit_serialize_stamps_offset():
    from app.api.audit import _serialize

    row = SimpleNamespace(
        id=7, ts=datetime(2026, 8, 10, 19, 55), action="X",
        user="op", payload_json={},
    )
    out = _serialize(row)
    assert out["ts"].endswith("+00:00")
    # Already-aware timestamps pass through unchanged.
    row2 = SimpleNamespace(
        id=8, ts=datetime(2026, 8, 10, 19, 55, tzinfo=UTC), action="X",
        user="op", payload_json={},
    )
    assert _serialize(row2)["ts"].endswith("+00:00")


# ─────────────── 2. baseline RTH entry gate ───────────────


def _runner(rth_only: bool):
    from app.modules.baseline.runner import BaselineRunner

    broker = SimpleNamespace(tick=AsyncMock(), on_fill=lambda cb: None)
    book_manager = SimpleNamespace(book_id_for=lambda sid: 1)
    r = BaselineRunner(
        broker=broker,
        book_manager=book_manager,
        book_repo=SimpleNamespace(),
        trade_repo=SimpleNamespace(),
        strategies=[SimpleNamespace(id="RSI2_REVERSION")],
        rth_only=rth_only,
    )
    r._warn_if_empty = AsyncMock()
    r._emit_for_strategy = AsyncMock()
    return r, broker


@pytest.mark.asyncio
async def test_rth_gate_blocks_entries_off_hours_but_broker_still_ticks(
    monkeypatch,
):
    r, broker = _runner(rth_only=True)
    monkeypatch.setattr(type(r), "_is_rth", staticmethod(lambda: False))
    await r.tick()
    r._emit_for_strategy.assert_not_awaited()   # no new entries
    broker.tick.assert_awaited_once()           # bookkeeping continues


@pytest.mark.asyncio
async def test_rth_gate_allows_entries_in_rth(monkeypatch):
    r, broker = _runner(rth_only=True)
    monkeypatch.setattr(type(r), "_is_rth", staticmethod(lambda: True))
    await r.tick()
    r._emit_for_strategy.assert_awaited_once()
    broker.tick.assert_awaited_once()


@pytest.mark.asyncio
async def test_default_ungated_for_demo_and_test_doubles(monkeypatch):
    r, broker = _runner(rth_only=False)
    monkeypatch.setattr(type(r), "_is_rth", staticmethod(lambda: False))
    await r.tick()
    r._emit_for_strategy.assert_awaited_once()  # DEMO posture: any hour


def test_is_rth_matches_orchestrator_definition():
    from zoneinfo import ZoneInfo

    from app.modules.baseline.runner import BaselineRunner
    from app.modules.strategies.orchestrator import ET, RTH_CLOSE, RTH_OPEN

    assert ET == ZoneInfo("America/New_York")
    # The gate imports the SAME constants — assert they exist and are
    # the documented 9:30/16:00 bounds so the engines can't drift.
    assert (RTH_OPEN.hour, RTH_OPEN.minute) == (9, 30)
    assert (RTH_CLOSE.hour, RTH_CLOSE.minute) == (16, 0)
    assert callable(BaselineRunner._is_rth)


# ─────────────── 3. report equity labels in LOCAL time (P.87) ───────────────


@pytest.mark.asyncio
async def test_equity_curve_labels_render_in_local_time():
    from app.modules.reports.deep_sections import build_deep_sections

    class _EqRepo:
        async def list_recent(self, limit=2000):
            # Naive-UTC snapshots; two points so the SVG builds.
            return [
                SimpleNamespace(
                    ts=datetime(2026, 8, 10, 19, 25),
                    account_equity=100_000.0, combined_pnl=0.0,
                    spy_close=620.0, qqq_close=550.0,
                ),
                SimpleNamespace(
                    ts=datetime(2026, 8, 10, 19, 55),
                    account_equity=100_040.0, combined_pnl=40.0,
                    spy_close=621.0, qqq_close=551.0,
                ),
            ]

    deep = await build_deep_sections(
        cadence="weekly",
        period_start=date(2026, 8, 10), period_end=date(2026, 8, 16),
        trades=[], equity_repo=_EqRepo(),
    )
    svg = deep.get("equity_svg") or ""
    # Machine-independent: expect whatever THIS machine's local zone
    # renders 19:55 UTC as (e.g. 13:55 for Mountain time).
    expected = (
        datetime(2026, 8, 10, 19, 55, tzinfo=UTC)
        .astimezone()
        .strftime("%H:%M")
    )
    assert expected in svg
    assert "local time" in svg     # the axis is explicitly labeled
    # And never the P.86 ET label or (unless local IS UTC) the raw digits.
    assert "times ET" not in svg
    if expected != "19:55":
        assert "19:55" not in svg
