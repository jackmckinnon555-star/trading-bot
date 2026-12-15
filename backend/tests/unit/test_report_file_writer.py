"""P.48 — report HTML file writer + folder resolver.

Verifies: HTML renders for both payload shapes (baseline + daily),
the filename scheme, idempotent overwrite, NO external asset
references (self-contained), and the Desktop folder resolver
fallback chain.
"""
from __future__ import annotations

from pathlib import Path

from app.modules.reports import report_file_writer as rfw


_BASELINE_PAYLOAD = {
    "aggregate": {
        "diversified_book_pnl_at_50k_total": 1234.56,
        "n_strategies_positive": 4,
        "n_strategies_total": 6,
        "best_strategy": "MOMENTUM_V2",
        "worst_strategy": "PAIRS_STAT_ARB",
    },
    "strategies": [
        {
            "strategy_id": "MOMENTUM_V2",
            "n_trades": 12,
            "win_rate": 0.58,
            "realized_pnl_sleeve": 432.10,
            "sharpe_observed": 1.4,
            "max_drawdown_pct": 0.06,
        },
    ],
    "period_start": "2026-06-01",
    "period_end": "2026-06-30",
}

_DAILY_PAYLOAD = {
    "period_label": "2026-06-10",
    "period_start": "2026-06-10",
    "period_end": "2026-06-10",
    "trades": 7,
    "win_rate": 0.71,
    "total_pnl": 88.25,
    "profit_factor": 2.1,
}


def test_render_html_baseline_shape_has_kpis_and_table():
    html = rfw.render_html(
        cadence="monthly",
        period_label="2026-06",
        payload=_BASELINE_PAYLOAD,
        narrative_md="**Strong** month. Discipline held.",
    )
    assert "<!DOCTYPE html>" in html
    assert "Monthly Report" in html
    assert "MOMENTUM_V2" in html
    # KPI label "Book P&L @ $50k" — `&` is HTML-escaped to `&amp;`.
    assert "Book P&amp;L" in html
    # markdown bold rendered
    assert "<strong>Strong</strong>" in html


def test_render_html_daily_shape():
    html = rfw.render_html(
        cadence="daily",
        period_label="2026-06-10",
        payload=_DAILY_PAYLOAD,
        narrative_md=None,
    )
    assert "Daily Report" in html
    assert "Total P&amp;L" in html
    assert "Win rate" in html


def test_render_html_is_self_contained_no_external_assets():
    html = rfw.render_html(
        cadence="weekly", period_label="2026-W24", payload=_BASELINE_PAYLOAD,
    )
    # No external stylesheet/script/img references.
    assert "<link" not in html
    assert "src=" not in html
    assert "http://" not in html
    # Inline <style> IS present (self-contained styling).
    assert "<style>" in html


def test_write_report_file_path_scheme(tmp_path: Path):
    out = rfw.write_report_file(
        cadence="quarterly",
        period_label="2026-Q2",
        html_str="<html>x</html>",
        output_root=tmp_path,
    )
    assert out == tmp_path / "quarterly" / "quarterly_2026-Q2.html"
    assert out.read_text(encoding="utf-8") == "<html>x</html>"


def test_write_report_file_sanitizes_label(tmp_path: Path):
    out = rfw.write_report_file(
        cadence="seasonal",
        period_label="2026/SELL MAY",
        html_str="<html>y</html>",
        output_root=tmp_path,
    )
    # Slashes + spaces collapse to '-'.
    assert out.parent == tmp_path / "seasonal"
    assert "/" not in out.name
    assert " " not in out.name


def test_write_is_idempotent_overwrite(tmp_path: Path):
    p1 = rfw.write_report_file(
        cadence="annual", period_label="2026",
        html_str="<html>first</html>", output_root=tmp_path,
    )
    p2 = rfw.write_report_file(
        cadence="annual", period_label="2026",
        html_str="<html>second</html>", output_root=tmp_path,
    )
    assert p1 == p2
    assert p2.read_text(encoding="utf-8") == "<html>second</html>"


def test_render_and_write_roundtrip(tmp_path: Path):
    out = rfw.render_and_write(
        cadence="daily",
        period_label="2026-06-10",
        payload=_DAILY_PAYLOAD,
        narrative_md="A quiet day.",
        output_root=tmp_path,
    )
    body = out.read_text(encoding="utf-8")
    assert "Daily Report" in body
    assert "A quiet day." in body


def test_reports_output_dir_honors_override(tmp_path: Path, monkeypatch):
    from app import paths

    # P.91 — conftest pins TRA_DATA_DIR for every test (user-data-dir
    # isolation). The P.83 rule is "isolation beats even the operator
    # override", so this test — which pins the OVERRIDE branch — must
    # explicitly run WITHOUT the isolation env (the override is a tmp path,
    # so nothing touches the real Desktop chain).
    # P.99 — running unisolated inside pytest needs the explicit opt-in.
    monkeypatch.setenv("TRA_ALLOW_DEFAULT_DATA_DIR", "1")
    monkeypatch.delenv("TRA_DATA_DIR", raising=False)
    override = tmp_path / "my reports"
    resolved = paths.reports_output_dir(str(override))
    assert resolved == override
    assert resolved.is_dir()  # created


# ─────────────────── P.83 — deep-section rendering ───────────────────


def test_deep_payload_renders_sections_and_stays_self_contained():
    """A payload carrying `deep` renders the new sections; the
    self-containment contract holds on the deep output too (the inline
    SVGs must not smuggle in xmlns/http)."""
    from app.modules.reports.report_charts import equity_curve_svg, hbar_svg

    payload = {
        "total_pnl": 42.0,
        "trades": 2,
        "win_rate": 0.5,
        "best_win": 60.0,
        "worst_loss": -18.0,
        "deep": {
            "narrative_auto": "This daily period closed 2 trades.",
            "equity_svg": equity_curve_svg([("a", 1.0), ("b", 2.0)]),
            "strategy_pnl_svg": hbar_svg([("ALPHA", 42.0)]),
            "attribution": {
                "summary": {"n_trades": 2},
                "by_reason": [{"reason": "TARGET", "n": 2,
                               "realized": 42.0}],
            },
            "slippage": [{"symbol": "AAPL", "n": 2, "avg_abs_bps": 3.1}],
        },
    }
    html_out = rfw.render_html(
        cadence="daily", period_label="2026-07-20", payload=payload,
        narrative_md=None,
    )
    assert "Account equity over the period" in html_out
    assert "Exits by reason" in html_out
    assert "Slippage by symbol" in html_out
    assert "closed 2 trades" in html_out
    assert "No narrative generated" not in html_out
    # Best win / worst loss KPIs (previously discarded digest fields).
    assert "Best win" in html_out and "Worst loss" in html_out
    # Self-containment (mirrors the pinned contract above).
    assert "src=" not in html_out
    assert "<link" not in html_out
    assert "http://" not in html_out


def test_projections_table_renders_for_baseline_payloads():
    payload = {
        "aggregate": {"diversified_book_pnl_at_50k_total": 10.0,
                      "n_strategies_positive": 1, "n_strategies_total": 1},
        "strategies": [{
            "strategy_id": "ALPHA", "n_trades": 1, "win_rate": 1.0,
            "realized_pnl_sleeve": 10.0, "sharpe_observed": 0.5,
            "max_drawdown_pct": 0.1,
            "projections": [{"capital": 50_000.0, "projected_pnl": 50.0,
                             "cost_drag_bps": 12.0,
                             "cost_drag_dollars": 6.0}],
        }],
    }
    html_out = rfw.render_html(
        cadence="monthly", period_label="2026-06", payload=payload,
        narrative_md=None,
    )
    assert "Projections by capital tier" in html_out
    assert "$50,000.00" in html_out


# ─────────────── P.85 — trend / risk / new attribution sections ───────────────


def test_render_trend_risk_and_new_attribution_sections():
    deep = {
        "trend": [
            {"label": "2026-W28", "n": 4, "realized": -20.0,
             "win_rate": 0.25, "current": False},
            {"label": "2026-W29", "n": 5, "realized": 110.83,
             "win_rate": 0.4, "current": True},
        ],
        "vs_prior": {"prior_label": "2026-W28", "prior_realized": -20.0,
                     "prior_n": 4, "realized_delta": 130.83,
                     "n_delta": 1, "win_rate_delta": 0.15},
        "risk": {
            "max_drawdown_pct": 0.0234,
            "worst_day": {"date": "2026-07-15", "realized": -55.0},
            "best_day": {"date": "2026-07-16", "realized": 80.0},
            "daily_pnl_stdev": 42.5,
            "longest_losing_streak": 3,
            "open_at_period_end": 2,
        },
        "attribution": {
            "by_weekday": [
                {"weekday": "Mon", "n": 2, "wins": 1, "realized": 12.0},
                {"weekday": "Fri", "n": 3, "wins": 2, "realized": -6.0},
            ],
            "by_symbol": [
                {"symbol": "NVDA", "n": 3, "wins": 2, "realized": 90.0},
            ],
            "hold_time": {
                "n": 5, "avg_hold_s": 7200.0, "median_hold_s": 5400.0,
                "buckets": [
                    {"bucket": "1–4h", "n": 5, "wins": 3, "realized": 40.0},
                ],
            },
        },
    }
    html = rfw.render_html(
        cadence="weekly", period_label="2026-W29",
        payload={"deep": deep}, narrative_md=None,
    )
    assert "Recent trend" in html
    assert "2026-W28" in html and "(this report)" in html
    assert "Risk &amp; drawdown" in html
    assert "2.34%" in html
    assert "Worst day (2026-07-15)" in html
    assert "Longest losing streak" in html and "3 trades" in html
    assert "P&amp;L by weekday (entry, ET)" in html
    assert "P&amp;L by symbol (top contributors)" in html
    assert "P&amp;L by hold time" in html
    assert "2.0 h" in html  # avg hold formatting
    # Self-containment holds with the new sections + trend sparkline.
    assert "src=" not in html and "http://" not in html
    assert "<link" not in html and "xmlns" not in html


def test_render_without_new_sections_unchanged():
    html = rfw.render_html(
        cadence="weekly", period_label="2026-W29",
        payload={"deep": {"attribution": {}}}, narrative_md=None,
    )
    assert "Recent trend" not in html
    assert "Risk &amp; drawdown" not in html
