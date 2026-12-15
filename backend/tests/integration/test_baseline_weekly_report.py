"""Baseline weekly report end-to-end (P.41.H Phase C).

Seeds a couple of closed baseline trades within the current ISO week,
runs the report generator without an Anthropic client, and verifies:
  - payload contains per-strategy projections at 4 capital tiers
  - DB row in `baseline_reports` is written + idempotent on re-run
  - artifact JSON file written under tmp_path
  - narrative_md is None when no Anthropic client
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_report_repo import BaselineReportRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo
from app.modules.baseline.weekly_report import (
    generate_baseline_report,
    generate_weekly_report,
)


@pytest.mark.asyncio
async def test_weekly_report_full_cycle(db, tmp_path: Path):
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    report_repo = BaselineReportRepo(db)

    # Two strategies, $10k each.
    book_a = await book_repo.open_book(
        strategy_id="MOMENTUM_V2", starting_equity=10_000.0,
    )
    book_b = await book_repo.open_book(
        strategy_id="CALENDAR_SEASONALITY", starting_equity=10_000.0,
    )

    # Seed some closed trades in the current ISO week.
    now = datetime.now(UTC).replace(tzinfo=None)
    for i, (book_id, sid, qty, entry, exit_, pnl) in enumerate([
        (book_a, "MOMENTUM_V2", 10, 195.0, 197.0, 20.0),
        (book_a, "MOMENTUM_V2", 5, 200.0, 199.0, -5.0),
        (book_b, "CALENDAR_SEASONALITY", 8, 450.0, 460.0, 80.0),
    ]):
        tid = await trade_repo.insert({
            "book_id": book_id,
            "strategy_id": sid,
            "symbol": "AAPL",
            "side": "BUY",
            "entry_time": now - timedelta(hours=24 - i),
            "entry_price": entry,
            "qty": qty,
            "status": "OPEN",
        })
        await trade_repo.mark_closed(
            tid,
            exit_time=now,
            exit_price=exit_,
            pnl=pnl,
            pnl_pct=pnl / (entry * qty),
            reason="TARGET" if pnl > 0 else "STOP",
        )

    envelope = await generate_weekly_report(
        book_repo=book_repo,
        trade_repo=trade_repo,
        report_repo=report_repo,
        anthropic=None,
        capital_tiers=[5_000.0, 25_000.0, 100_000.0, 500_000.0],
        sleeve_equity=10_000.0,
        artifacts_root=tmp_path / "baseline_reports",
    )

    payload = envelope.payload
    assert payload["iso_week"] == envelope.iso_week
    assert len(payload["strategies"]) == 2
    for row in payload["strategies"]:
        assert row["strategy_id"] in {"MOMENTUM_V2", "CALENDAR_SEASONALITY"}
        assert len(row["projections"]) == 4
        capitals = [p["capital"] for p in row["projections"]]
        assert capitals == [5_000.0, 25_000.0, 100_000.0, 500_000.0]

    assert envelope.narrative_md is None  # no Anthropic
    assert envelope.report_id is not None
    assert envelope.artifact_path is not None
    artifact = Path(envelope.artifact_path)
    assert artifact.exists()
    reloaded = json.loads(artifact.read_text())
    assert reloaded["iso_week"] == envelope.iso_week
    assert reloaded["aggregate"]["n_strategies_total"] == 2

    # ── Re-run is idempotent ──
    envelope_again = await generate_weekly_report(
        book_repo=book_repo,
        trade_repo=trade_repo,
        report_repo=report_repo,
        anthropic=None,
        capital_tiers=[5_000.0, 25_000.0, 100_000.0, 500_000.0],
        sleeve_equity=10_000.0,
        artifacts_root=tmp_path / "baseline_reports",
    )
    assert envelope_again.report_id == envelope.report_id


@pytest.mark.asyncio
async def test_weekly_report_no_books_returns_empty_payload(db, tmp_path: Path):
    """No books → still writes a report row with empty strategies list."""
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    report_repo = BaselineReportRepo(db)

    envelope = await generate_weekly_report(
        book_repo=book_repo,
        trade_repo=trade_repo,
        report_repo=report_repo,
        anthropic=None,
        capital_tiers=[5_000.0, 100_000.0],
        sleeve_equity=10_000.0,
        artifacts_root=tmp_path / "baseline_reports",
    )
    assert envelope.payload["strategies"] == []
    assert envelope.payload["aggregate"]["best_strategy"] is None
    assert envelope.payload["aggregate"]["worst_strategy"] is None
    assert envelope.report_id is not None


# ───────────────────────── P.41.I — MONTHLY + ANNUAL ─────────────────────────


@pytest.mark.asyncio
async def test_monthly_report_writes_distinct_row(db, tmp_path: Path):
    """MONTHLY report writes its own row in `baseline_reports` keyed on
    `(tenant, MONTHLY, YYYY-MM)`. Coexists with the same week's WEEKLY row."""
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    report_repo = BaselineReportRepo(db)

    # WEEKLY first
    weekly = await generate_baseline_report(
        period_kind="WEEKLY",
        book_repo=book_repo,
        trade_repo=trade_repo,
        report_repo=report_repo,
        anthropic=None,
        capital_tiers=[5_000.0, 100_000.0],
        sleeve_equity=10_000.0,
        artifacts_root=tmp_path / "baseline_reports",
    )

    # MONTHLY next
    monthly = await generate_baseline_report(
        period_kind="MONTHLY",
        book_repo=book_repo,
        trade_repo=trade_repo,
        report_repo=report_repo,
        anthropic=None,
        capital_tiers=[5_000.0, 100_000.0],
        sleeve_equity=10_000.0,
        artifacts_root=tmp_path / "baseline_reports",
    )

    assert monthly.period_kind == "MONTHLY"
    assert len(monthly.period_label) == 7  # "YYYY-MM"
    assert monthly.period_label[4] == "-"
    # Different report IDs (different rows in DB)
    assert monthly.report_id != weekly.report_id
    # Artifact is in the monthly subfolder
    assert Path(monthly.artifact_path).parent.name == "monthly"


@pytest.mark.asyncio
async def test_annual_report_writes_distinct_row(db, tmp_path: Path):
    annual = await generate_baseline_report(
        period_kind="ANNUAL",
        book_repo=BaselineBookRepo(db),
        trade_repo=BaselineTradeRepo(db),
        report_repo=BaselineReportRepo(db),
        anthropic=None,
        capital_tiers=[5_000.0, 100_000.0],
        sleeve_equity=10_000.0,
        artifacts_root=tmp_path / "baseline_reports",
    )

    assert annual.period_kind == "ANNUAL"
    assert len(annual.period_label) == 4  # "YYYY"
    assert annual.period_label.isdigit()
    assert Path(annual.artifact_path).parent.name == "annual"


@pytest.mark.asyncio
async def test_monthly_report_idempotent_on_rerun(db, tmp_path: Path):
    """Re-running MONTHLY for the same month upserts onto the same row."""
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    report_repo = BaselineReportRepo(db)

    e1 = await generate_baseline_report(
        period_kind="MONTHLY",
        book_repo=book_repo,
        trade_repo=trade_repo,
        report_repo=report_repo,
        anthropic=None,
        capital_tiers=[5_000.0],
        sleeve_equity=10_000.0,
        artifacts_root=tmp_path / "baseline_reports",
    )
    e2 = await generate_baseline_report(
        period_kind="MONTHLY",
        book_repo=book_repo,
        trade_repo=trade_repo,
        report_repo=report_repo,
        anthropic=None,
        capital_tiers=[5_000.0],
        sleeve_equity=10_000.0,
        artifacts_root=tmp_path / "baseline_reports",
    )
    assert e1.report_id == e2.report_id
    assert e1.period_label == e2.period_label
