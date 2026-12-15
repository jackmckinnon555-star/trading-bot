"""P.90 C11 — report failures + gaps stop being silent.

Pins:
  * `due_reports(truncation=...)` reports how many missed weekdays the
    catch-up cap DROPPED, and `run_report_tick` audits it
    (REPORT_CATCHUP_TRUNCATED).
  * `_maybe_email` records a FAILED send: REPORT_EMAIL_FAILED audit (coarse
    category only) + `report_email_last_error` persisted to engine_state;
    a later success clears it.
  * `build_deep_sections` annotates equity-curve DATA GAPS (>4h between
    in-period snapshots = the app was off) and the renderer prints the
    note — while tolerating payloads without the new field.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.modules.reports.report_scheduler import due_reports
from app.modules.reports.scheduler_runner import (
    ReportTickDeps,
    _maybe_email,
    run_report_tick,
)

_ET = ZoneInfo("America/New_York")


class _AuditSpy:
    def __init__(self):
        self.actions: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.actions.append((action, payload))


class _StateRepo:
    def __init__(self, initial=None):
        self.store = dict(initial or {})

    async def get(self, k):
        return self.store.get(k)

    async def set(self, k, v):
        self.store[k] = v


# ── catch-up truncation ──────────────────────────────────────────────────


def test_due_reports_reports_dropped_days():
    now = datetime(2026, 8, 12, 17, 0, tzinfo=_ET)  # Wed, past cutoff
    trunc: dict[str, int] = {}
    due = due_reports(
        now,
        {"daily": "2026-07-01"},  # ~30 missed weekdays
        truncation=trunc,
    )
    dailies = [d for d in due if d.cadence == "daily"]
    assert len(dailies) == 10  # capped
    assert trunc["daily_dropped_days"] > 0


def test_due_reports_no_drop_when_current():
    now = datetime(2026, 8, 12, 17, 0, tzinfo=_ET)
    trunc: dict[str, int] = {}
    due_reports(now, {"daily": "2026-08-12"}, truncation=trunc)
    assert trunc["daily_dropped_days"] == 0


@pytest.mark.asyncio
async def test_tick_audits_catchup_truncation(tmp_path):
    audit = _AuditSpy()

    class _RaisingTrades:
        async def list_closed_on(self, day):
            raise RuntimeError("boom")  # generation fails; audit fired first

    deps = ReportTickDeps(
        db=None,
        trades_repo=_RaisingTrades(),
        engine_state_repo=_StateRepo({"report_last_sent": {
            "daily": "2026-07-01",
            "weekly": "2026-W32", "monthly": "2026-07",
            "quarterly": "2026-Q2", "seasonal": "2026-BEST6",
            "annual": "2025",
        }}),
        settings=SimpleNamespace(
            daily_report_cron_hour=16, daily_report_cron_minute=5,
        ),
        audit_logger=audit,
        baseline_runner=None,
    )
    await run_report_tick(
        deps,
        now_et=datetime(2026, 8, 12, 17, 0, tzinfo=_ET),
        output_root=tmp_path,
    )
    actions = [a for a, _ in audit.actions]
    assert "REPORT_CATCHUP_TRUNCATED" in actions
    payload = dict(audit.actions)["REPORT_CATCHUP_TRUNCATED"]
    assert payload["dropped_days"] > 0


# ── email failure recording ──────────────────────────────────────────────


def _email_deps(audit, state):
    return ReportTickDeps(
        db=None,
        trades_repo=None,
        engine_state_repo=state,
        settings=SimpleNamespace(),
        audit_logger=audit,
    )


@pytest.mark.asyncio
async def test_failed_email_is_audited_and_persisted(tmp_path, monkeypatch):
    import app.modules.notifier.email_sender as es

    monkeypatch.setattr(
        es, "load_email_config",
        lambda *a, **k: SimpleNamespace(
            enabled=True, recipients=["op@x"], sender="s", password="p",
        ),
    )

    async def _fail(*a, **k):
        return False, "smtp_auth_failed"

    monkeypatch.setattr(es, "send_report_email", _fail)

    out = tmp_path / "daily_2026-08-12.html"
    out.write_text("<html>x</html>", encoding="utf-8")
    audit, state = _AuditSpy(), _StateRepo()
    d = SimpleNamespace(cadence="daily", period_label="2026-08-12")
    await _maybe_email(_email_deps(audit, state), d, out)

    actions = dict(audit.actions)
    assert "REPORT_EMAIL_FAILED" in actions
    assert actions["REPORT_EMAIL_FAILED"]["error_category"] == "smtp_auth_failed"
    err = state.store["report_email_last_error"]
    assert err["category"] == "smtp_auth_failed"
    assert err["at"]  # ISO timestamp present
    # Never SMTP detail / credentials in the payload.
    assert "password" not in str(actions["REPORT_EMAIL_FAILED"]).lower()


@pytest.mark.asyncio
async def test_successful_email_clears_last_error(tmp_path, monkeypatch):
    import app.modules.notifier.email_sender as es

    monkeypatch.setattr(
        es, "load_email_config",
        lambda *a, **k: SimpleNamespace(
            enabled=True, recipients=["op@x"], sender="s", password="p",
        ),
    )

    async def _ok(*a, **k):
        return True, None

    monkeypatch.setattr(es, "send_report_email", _ok)

    out = tmp_path / "daily_2026-08-12.html"
    out.write_text("<html>x</html>", encoding="utf-8")
    audit = _AuditSpy()
    state = _StateRepo({"report_email_last_error": {"category": "old"}})
    d = SimpleNamespace(cadence="daily", period_label="2026-08-12")
    await _maybe_email(_email_deps(audit, state), d, out)

    assert state.store["report_email_last_error"] is None
    assert "REPORT_EMAILED" in dict(audit.actions)


# ── equity data-gap annotation ───────────────────────────────────────────


def _snap(ts: datetime, equity: float):
    return SimpleNamespace(ts=ts, account_equity=equity, combined_pnl=None)


class _EquityRepo:
    def __init__(self, snaps):
        self._snaps = snaps

    async def list_recent(self, limit=500):
        return list(self._snaps)


@pytest.mark.asyncio
async def test_deep_sections_annotates_equity_gap():
    from datetime import date

    from app.modules.reports.deep_sections import build_deep_sections

    snaps = [
        _snap(datetime(2026, 8, 11, 10, 0), 100_000.0),
        _snap(datetime(2026, 8, 11, 10, 30), 100_050.0),
        # 7h hole — the app was off.
        _snap(datetime(2026, 8, 11, 17, 30), 100_020.0),
        _snap(datetime(2026, 8, 11, 18, 0), 100_030.0),
    ]
    deep = await build_deep_sections(
        cadence="weekly",
        period_start=date(2026, 8, 10),
        period_end=date(2026, 8, 12),
        trades=[],
        equity_repo=_EquityRepo(snaps),
        strategy_repo=None,
        conviction_repo=None,
    )
    gaps = deep.get("equity_data_gaps")
    assert gaps and len(gaps) == 1
    assert deep.get("equity_gap_note", "").startswith("Data gaps")


@pytest.mark.asyncio
async def test_deep_sections_no_gap_when_contiguous():
    from datetime import date, timedelta

    from app.modules.reports.deep_sections import build_deep_sections

    base = datetime(2026, 8, 11, 10, 0)
    snaps = [
        _snap(base + timedelta(minutes=30 * i), 100_000.0 + i) for i in range(8)
    ]
    deep = await build_deep_sections(
        cadence="weekly",
        period_start=date(2026, 8, 10),
        period_end=date(2026, 8, 12),
        trades=[],
        equity_repo=_EquityRepo(snaps),
        strategy_repo=None,
        conviction_repo=None,
    )
    assert "equity_data_gaps" not in deep


# ── tolerant renderer ────────────────────────────────────────────────────


def test_renderer_prints_gap_note_and_tolerates_absence(tmp_path):
    from app.modules.reports.report_file_writer import render_and_write

    payload = {
        "period_label": "2026-W33",
        "deep": {
            "equity_svg": "<svg viewBox='0 0 10 10'></svg>",
            "equity_gap_note": "Data gaps: the app was not running…",
        },
    }
    p = render_and_write(
        cadence="weekly", period_label="2026-W33", payload=payload,
        narrative_md=None, output_root=tmp_path,
    )
    html = Path(p).read_text(encoding="utf-8")
    assert "Data gaps" in html
    assert "src=" not in html and "http://" not in html  # self-contained

    # Absent field (old payloads) → renders without the note, no crash.
    payload2 = {
        "period_label": "2026-W34",
        "deep": {"equity_svg": "<svg viewBox='0 0 10 10'></svg>"},
    }
    p2 = render_and_write(
        cadence="weekly", period_label="2026-W34", payload=payload2,
        narrative_md=None, output_root=tmp_path,
    )
    assert "Data gaps" not in Path(p2).read_text(encoding="utf-8")
