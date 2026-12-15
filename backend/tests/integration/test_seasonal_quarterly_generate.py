"""P.48 — QUARTERLY + SEASONAL report generation + HTML write.

Mirrors the MONTHLY/ANNUAL coverage in test_baseline_weekly_report.py
for the two new period kinds, and additionally exercises the P.48
HTML file writer over the generated payload so the full
generate → render → write pipeline is proven end-to-end.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_report_repo import BaselineReportRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo
from app.modules.baseline.weekly_report import generate_baseline_report
from app.modules.reports import report_file_writer as rfw


@pytest.mark.asyncio
async def test_quarterly_report_writes_distinct_row(db, tmp_path: Path):
    env = await generate_baseline_report(
        period_kind="QUARTERLY",
        book_repo=BaselineBookRepo(db),
        trade_repo=BaselineTradeRepo(db),
        report_repo=BaselineReportRepo(db),
        anthropic=None,
        capital_tiers=[5_000.0, 100_000.0],
        sleeve_equity=10_000.0,
        artifacts_root=tmp_path / "baseline_reports",
    )
    assert env.period_kind == "QUARTERLY"
    # Label "YYYY-Qn".
    assert env.period_label[4:6] == "-Q"
    assert env.period_label[6].isdigit()
    assert Path(env.artifact_path).parent.name == "quarterly"


@pytest.mark.asyncio
async def test_seasonal_report_writes_distinct_row(db, tmp_path: Path):
    env = await generate_baseline_report(
        period_kind="SEASONAL",
        book_repo=BaselineBookRepo(db),
        trade_repo=BaselineTradeRepo(db),
        report_repo=BaselineReportRepo(db),
        anthropic=None,
        capital_tiers=[5_000.0, 100_000.0],
        sleeve_equity=10_000.0,
        artifacts_root=tmp_path / "baseline_reports",
    )
    assert env.period_kind == "SEASONAL"
    assert env.period_label.endswith("BEST6") or env.period_label.endswith("SELLMAY")
    assert Path(env.artifact_path).parent.name == "seasonal"


@pytest.mark.asyncio
async def test_quarterly_idempotent_on_rerun(db, tmp_path: Path):
    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    report_repo = BaselineReportRepo(db)
    e1 = await generate_baseline_report(
        period_kind="QUARTERLY", book_repo=book_repo, trade_repo=trade_repo,
        report_repo=report_repo, anthropic=None, capital_tiers=[5_000.0],
        sleeve_equity=10_000.0, artifacts_root=tmp_path / "baseline_reports",
    )
    e2 = await generate_baseline_report(
        period_kind="QUARTERLY", book_repo=book_repo, trade_repo=trade_repo,
        report_repo=report_repo, anthropic=None, capital_tiers=[5_000.0],
        sleeve_equity=10_000.0, artifacts_root=tmp_path / "baseline_reports",
    )
    assert e1.report_id == e2.report_id
    assert e1.period_label == e2.period_label


@pytest.mark.asyncio
async def test_generate_then_write_html_pipeline(db, tmp_path: Path):
    """The unified scheduler's exact sequence: generate a baseline
    report, then render+write its payload to an HTML file on disk."""
    env = await generate_baseline_report(
        period_kind="SEASONAL",
        book_repo=BaselineBookRepo(db),
        trade_repo=BaselineTradeRepo(db),
        report_repo=BaselineReportRepo(db),
        anthropic=None,
        capital_tiers=[5_000.0, 100_000.0],
        sleeve_equity=10_000.0,
        artifacts_root=tmp_path / "baseline_reports",
    )
    out = rfw.render_and_write(
        cadence="seasonal",
        period_label=env.period_label,
        payload=env.payload,
        narrative_md=env.narrative_md,
        output_root=tmp_path / "TRA Trading Reports",
    )
    assert out.exists()
    assert out.parent.name == "seasonal"
    body = out.read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in body
    assert "Seasonal Report" in body
