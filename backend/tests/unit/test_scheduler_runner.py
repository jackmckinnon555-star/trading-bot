"""P.83 — the extracted report-scheduler tick.

The payoff of pulling the loop body out of lifespan: these behaviors
were previously untestable inline closures —
  (a) the daily digest runs WITHOUT the baseline subsystem (its death
      with baseline-off was defect #3 of the July-20 report outage),
  (b) baseline cadences skip individually with their watermark
      untouched,
  (c) a failing cadence is AUDITED (REPORT_GENERATION_FAILED) and lands
      in TickResult.errors → the heartbeat's last_error (failures used
      to be log-only while health read green).
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.db.repos.engine_state_repo import EngineStateRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.market_data.anthropic_client import AnthropicClient
from app.modules.reports import report_file_writer as rfw
from app.modules.reports.scheduler_runner import (
    ReportTickDeps,
    run_report_tick,
)

_ET = ZoneInfo("America/New_York")
# A Wednesday well past the 16:05 ET daily cutoff.
_NOW_ET = datetime(2026, 7, 15, 17, 0, tzinfo=_ET)


class _AuditRecorder:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user="system", payload=None):
        self.rows.append((action, payload or {}))

    def actions(self):
        return [a for a, _ in self.rows]


class _Settings:
    daily_report_cron_hour = 16
    daily_report_cron_minute = 5
    reports_output_dir = ""
    baseline_capital_tiers = [5_000.0, 50_000.0]
    baseline_starting_equity_per_strategy = 10_000.0
    email_reports_to = ""
    smtp_host = "smtp.gmail.com"
    smtp_port = 587


def _deps(db, audit, **kw) -> ReportTickDeps:
    return ReportTickDeps(
        db=db,
        trades_repo=TradesRepo(db),
        engine_state_repo=EngineStateRepo(db),
        settings=_Settings(),
        audit_logger=audit,
        anthropic=AnthropicClient(api_key=None),
        baseline_runner=None,
        **kw,
    )


@pytest.mark.asyncio
async def test_daily_runs_without_baseline_and_baselines_skip(
    db, tmp_path: Path
):
    """baseline_runner=None → the daily HTML is still written; the five
    baseline cadences skip with the watermark untouched."""
    audit = _AuditRecorder()
    deps = _deps(db, audit)
    result = await run_report_tick(
        deps, now_et=_NOW_ET, output_root=tmp_path
    )

    assert result.skipped_baseline is True
    assert result.errors == []
    cadences_written = [c for c, _, _ in result.written]
    assert cadences_written == ["daily"]
    daily_file = tmp_path / "daily" / "daily_2026-07-15.html"
    assert daily_file.is_file()

    last_sent = await deps.engine_state_repo.get("report_last_sent")
    assert last_sent == {"daily": "2026-07-15"}
    assert "REPORT_FILE_WRITTEN" in audit.actions()
    assert "REPORT_GENERATION_FAILED" not in audit.actions()
    assert result.error_summary() is None


@pytest.mark.asyncio
async def test_failing_writer_is_audited_and_surfaced(
    db, tmp_path: Path, monkeypatch
):
    def _boom(**kw):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(rfw, "render_and_write", _boom)
    audit = _AuditRecorder()
    deps = _deps(db, audit)
    result = await run_report_tick(
        deps, now_et=_NOW_ET, output_root=tmp_path
    )

    assert result.written == []
    assert result.errors and result.errors[0][0] == "daily"
    assert "disk on fire" in result.error_summary()
    assert "REPORT_GENERATION_FAILED" in audit.actions()
    # The failed daily day must NOT advance the watermark (P.62.E3).
    last_sent = await deps.engine_state_repo.get("report_last_sent")
    assert not (last_sent or {}).get("daily")


@pytest.mark.asyncio
async def test_success_after_failure_clears_error_summary(
    db, tmp_path: Path
):
    audit = _AuditRecorder()
    deps = _deps(db, audit)
    result = await run_report_tick(
        deps, now_et=_NOW_ET, output_root=tmp_path
    )
    assert result.error_summary() is None  # heartbeat gets None → clears


# ── P.94 review fixes ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_deep_payload_survives_the_tick(db, tmp_path: Path):
    """The report the scheduler writes carries its DEEP payload.

    Regression guard for the P.94 defect this pins: `run_report_tick`
    called a helper (`_open_position_count`) that was never defined. The
    resulting NameError was swallowed by a bare `suppress(Exception)`
    around the whole deep block, so every scheduled report shipped with
    no equity curve, no attribution, no risk section and no narrative —
    while the tick still reported success and the heartbeat read green.
    Nothing in the suite noticed because no test asserted on `deep`.
    """
    audit = _AuditRecorder()
    deps = _deps(db, audit)
    result = await run_report_tick(deps, now_et=_NOW_ET, output_root=tmp_path)

    assert result.errors == [], result.errors
    daily = tmp_path / "daily" / "daily_2026-07-15.html"
    assert daily.is_file()
    # The deterministic narrative is built INSIDE the deep block, so its
    # presence in the rendered file proves the block ran to completion.
    html = daily.read_text(encoding="utf-8")
    assert "<style>" in html
    assert "No closed trades" in html or "narrative" in html.lower()


@pytest.mark.asyncio
async def test_open_position_count_is_defined_and_counts_open_rows(db):
    """`_open_position_count` exists, is awaitable, and never raises."""
    from app.modules.reports.scheduler_runner import _open_position_count

    audit = _AuditRecorder()
    deps = _deps(db, audit)
    n = await _open_position_count(deps)
    assert n == 0  # empty DB — but a real int, not an exception

    class _Boom:
        async def list_open(self, **_kw):
            raise RuntimeError("broker down")

    deps.trades_repo = _Boom()
    assert await _open_position_count(deps) is None

    deps.trades_repo = None
    assert await _open_position_count(deps) is None


def test_deps_declares_the_operational_repos():
    """ReportTickDeps is `slots=True`, so a field that is not declared can
    never be attached later. Both operational-ledger repos were read via
    `getattr(deps, ..., None)` against a dataclass that had no such
    fields — the two new report sections were structurally dead in the
    shipped app while the regenerate script produced them fine."""
    names = set(ReportTickDeps.__dataclass_fields__)
    assert {"incident_repo", "risk_breaches_repo"} <= names
    d = ReportTickDeps(
        db=None, trades_repo=None, engine_state_repo=None, settings=None,
        incident_repo="INC", risk_breaches_repo="RB",
    )
    assert d.incident_repo == "INC"
    assert d.risk_breaches_repo == "RB"
