"""P.48 — daily report path: build digest → persist → render HTML file.

The unified report scheduler's daily branch (lifespan) does exactly
this sequence for the most-recently-completed trading day. The cron
itself is embedded in an asyncio loop, so this test exercises its
constituent steps end-to-end with the same repos + builder.
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from app.db.repos.daily_report_repo import DailyReportRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.market_data.anthropic_client import AnthropicClient
from app.modules.notifier.daily_report import DailyReportBuilder, compute_digest
from app.modules.reports import report_file_writer as rfw


@pytest.mark.asyncio
async def test_daily_report_builds_persists_and_writes_html(db, tmp_path: Path):
    trades_repo = TradesRepo(db)
    day = date(2026, 6, 10)
    dt = datetime(2026, 6, 10, 15, 30)

    # Seed two CLOSED trades that exited on `day`.
    for sym, qty, entry, exit_, pnl in [
        ("AAPL", 10, 195.0, 198.0, 30.0),
        ("MSFT", 5, 400.0, 396.0, -20.0),
    ]:
        tid = await trades_repo.insert({
            "symbol": sym,
            "side": "BUY",
            "entry_time": dt,
            "entry_price": entry,
            "qty": qty,
            "status": "OPEN",
            "source": "PRIMARY",
        })
        await trades_repo.mark_closed(
            tid,
            exit_time=dt,
            exit_price=exit_,
            pnl=pnl,
            pnl_pct=pnl / (entry * qty),
            reason="TARGET" if pnl > 0 else "STOP",
        )

    # P.50.B3 — the scheduler now filters in SQL via list_closed_on.
    day_trades = await trades_repo.list_closed_on(day)
    assert len(day_trades) == 2
    assert all(t.status == "CLOSED" for t in day_trades)

    # Build (no Anthropic → numeric fallback narrative).
    builder = DailyReportBuilder(
        anthropic=AnthropicClient(api_key=None),
        reports_repo=DailyReportRepo(db),
        broadcaster=None,
    )
    res = await builder.build(trades=day_trades, day=day)
    assert res["trades"] == 2
    assert res["narrative_md"]  # non-empty (numeric fallback)

    # Persisted to daily_reports + readable back.
    got = await DailyReportRepo(db).get_for_date(day)
    assert got is not None
    assert got.trades == 2

    # Render HTML from the digest payload + write the file.
    digest = compute_digest(day_trades, day=day)
    payload = {
        "period_label": day.isoformat(),
        "period_start": day.isoformat(),
        "period_end": day.isoformat(),
        "trades": digest.trades,
        "win_rate": digest.win_rate,
        "total_pnl": digest.total_pnl,
        "profit_factor": digest.profit_factor,
    }
    out = rfw.render_and_write(
        cadence="daily",
        period_label=day.isoformat(),
        payload=payload,
        narrative_md=res["narrative_md"],
        output_root=tmp_path / "TRA Trading Reports",
    )
    assert out == tmp_path / "TRA Trading Reports" / "daily" / "daily_2026-06-10.html"
    body = out.read_text(encoding="utf-8")
    assert "Daily Report" in body
    assert "Total P&amp;L" in body


@pytest.mark.asyncio
async def test_daily_report_repo_idempotent(db):
    repo = DailyReportRepo(db)
    day = date(2026, 6, 11)
    id1 = await repo.upsert(date=day, trades=3, total_pnl=12.5)
    id2 = await repo.upsert(date=day, trades=5, total_pnl=40.0)
    assert id1 == id2
    got = await repo.get_for_date(day)
    assert got.trades == 5
    assert got.total_pnl == 40.0
