"""P.48 — render reports as self-contained HTML files on disk.

The operator asked for report FILES written "somewhere easily
accessible" (not email). This module turns a report payload (the
dict produced by `generate_baseline_report` for baseline cadences,
or a daily-digest dict) into a single styled HTML document with
inline CSS — no external assets, opens on double-click in any
browser, prints to PDF if wanted — and writes it under
`<reports_output_dir>/<cadence>/<cadence>_<period_label>.html`.

Pure-ish: `render_html()` has no side effects; `write_report_file()`
does the disk write + returns the Path. Both are easy to unit-test.
"""
from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from app import paths

log = structlog.get_logger("reports.file_writer")

# Canonical cadence keys → subfolder + human label.
CADENCES: dict[str, str] = {
    "daily": "Daily",
    "weekly": "Weekly",
    "monthly": "Monthly",
    "quarterly": "Quarterly",
    "seasonal": "Seasonal",
    "annual": "Annual",
}


def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _fmt_money(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return _esc(v)
    sign = "-" if f < 0 else ""
    return f"{sign}${abs(f):,.2f}"


def _fmt_pct(v: Any) -> str:
    try:
        return f"{float(v) * 100:.1f}%"
    except (TypeError, ValueError):
        return _esc(v)


def _markdown_to_html(md: str | None) -> str:
    """Minimal markdown → HTML. Handles paragraphs + bold/italic +
    inline code. Reports use plain 3-paragraph narratives, so a full
    parser is overkill; this keeps zero dependencies."""
    if not md:
        return "<p class='muted'>No narrative generated for this period.</p>"
    safe = html.escape(md)
    safe = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe)
    safe = re.sub(r"\*(.+?)\*", r"<em>\1</em>", safe)
    safe = re.sub(r"`(.+?)`", r"<code>\1</code>", safe)
    paras = [p.strip() for p in re.split(r"\n\s*\n", safe) if p.strip()]
    return "\n".join(f"<p>{p}</p>" for p in paras)


# ─────────────── P.83 — deep-section rendering helpers ───────────────


def _section(title: str, inner: str) -> str:
    if not inner:
        return ""
    return f"<h2 class='sect'>{_esc(title)}</h2>{inner}"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    """Rows are PRE-RENDERED cell HTML (caller escapes values)."""
    if not rows:
        return ""
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows
    )
    return (
        f"<table><thead><tr>{head}</tr></thead>"
        f"<tbody>{body}</tbody></table>"
    )


def _money_cell(v: Any) -> str:
    cls = "pos" if (v or 0) >= 0 else "neg"
    return f"<span class='{cls}'>{_fmt_money(v)}</span>"


def _render_deep(deep: dict[str, Any], cadence: str) -> str:
    """P.83 — render whatever deep sections are present; every key is
    optional so pre-P.83 payloads (and test fixtures) render unchanged."""
    if not deep:
        return ""
    out: list[str] = []
    attribution = deep.get("attribution") or {}

    # ── P.85 — recent trend strip (the trajectory, oldest → newest) ──
    trend = deep.get("trend") or []
    if trend:
        from app.modules.reports.report_charts import sparkline_svg

        spark = sparkline_svg(
            [float(r.get("realized") or 0) for r in trend]
        ) or ""
        rows = []
        for r in trend:
            label = _esc(r.get("label"))
            if r.get("current"):
                label = f"<strong>{label}</strong> (this report)"
            rows.append([
                label, _esc(r.get("n", 0)),
                _fmt_pct(r.get("win_rate")),
                _money_cell(r.get("realized")),
            ])
        inner = _table(["Period", "Trades", "Win rate", "Realized"], rows)
        if spark:
            inner += f"<div class='chart'>{spark}</div>"
        vs = deep.get("vs_prior") or {}
        if vs:
            delta = float(vs.get("realized_delta") or 0)
            word = "up" if delta >= 0 else "down"
            inner += (
                f"<p>vs prior period ({_esc(vs.get('prior_label'))}):"
                f" {word} {_money_cell(abs(delta))}</p>"
            )
        out.append(_section("Recent trend", inner))

    # ── P.85 — risk & drawdown ──
    risk = deep.get("risk") or {}
    if risk:
        rows = []
        if risk.get("max_drawdown_pct") is not None:
            rows.append(["Max drawdown (account, in period)",
                         _esc(f"{float(risk['max_drawdown_pct']) * 100:.2f}%")])
        if risk.get("worst_day"):
            wd = risk["worst_day"]
            rows.append([f"Worst day ({_esc(wd.get('date'))})",
                         _money_cell(wd.get("realized"))])
        if risk.get("best_day"):
            bd = risk["best_day"]
            rows.append([f"Best day ({_esc(bd.get('date'))})",
                         _money_cell(bd.get("realized"))])
        if risk.get("daily_pnl_stdev") is not None:
            rows.append(["Daily P&L volatility (stdev)",
                         _money_cell(risk["daily_pnl_stdev"])])
        if risk.get("longest_losing_streak") is not None:
            rows.append(["Longest losing streak",
                         _esc(f"{risk['longest_losing_streak']} trades")])
        if risk.get("open_at_period_end") is not None:
            rows.append(["Positions open at period end",
                         _esc(risk["open_at_period_end"])])
        if rows:
            out.append(_section("Risk & drawdown", _table(["", ""], rows)))

    if deep.get("equity_svg"):
        # P.90 C11 — surface data gaps (app off) under the chart so a flat
        # stretch is never read as a quiet market. Tolerant of payloads
        # without the field (pre-P.90 reports re-render unchanged).
        _gap_html = ""
        if deep.get("equity_gap_note"):
            _gap_html = (
                "<p style='font-size:12px;color:#888;font-style:italic;"
                f"margin:4px 0 0'>{_esc(str(deep['equity_gap_note']))}</p>"
            )
        out.append(_section(
            "Account equity over the period",
            f"<div class='chart'>{deep['equity_svg']}</div>{_gap_html}",
        ))

    if deep.get("strategy_pnl_svg"):
        out.append(_section("P&L by strategy",
                            f"<div class='chart'>{deep['strategy_pnl_svg']}</div>"))

    by_regime = attribution.get("by_regime") or []
    if by_regime:
        out.append(_section("P&L by market regime", _table(
            ["Regime", "Trades", "Realized", "Win rate"],
            [[_esc(r.get("regime") or "unclassified"), _esc(r.get("n", 0)),
              _money_cell(r.get("realized")), _fmt_pct(r.get("win_rate"))]
             for r in by_regime],
        )))

    by_reason = attribution.get("by_reason") or []
    if by_reason:
        out.append(_section("Exits by reason", _table(
            ["Exit reason", "Trades", "Realized"],
            [[_esc(r.get("reason") or "—"), _esc(r.get("n", 0)),
              _money_cell(r.get("realized"))] for r in by_reason],
        )))

    by_hour = attribution.get("by_hour") or []
    if by_hour:
        out.append(_section("P&L by entry hour (ET)", _table(
            ["Hour", "Trades", "Realized"],
            [[_esc(f"{r.get('hour_et', r.get('hour', '—'))}:00"), _esc(r.get("n", 0)),
              _money_cell(r.get("realized"))] for r in by_hour],
        )))

    # ── P.85 — weekday / symbol / hold-time attribution ──
    by_weekday = attribution.get("by_weekday") or []
    if len(by_weekday) > 1:
        out.append(_section("P&L by weekday (entry, ET)", _table(
            ["Weekday", "Trades", "Wins", "Realized"],
            [[_esc(r.get("weekday")), _esc(r.get("n", 0)),
              _esc(r.get("wins", 0)), _money_cell(r.get("realized"))]
             for r in by_weekday],
        )))

    by_symbol = attribution.get("by_symbol") or []
    if by_symbol:
        out.append(_section("P&L by symbol (top contributors)", _table(
            ["Symbol", "Trades", "Wins", "Realized"],
            [[_esc(r.get("symbol")), _esc(r.get("n", 0)),
              _esc(r.get("wins", 0)), _money_cell(r.get("realized"))]
             for r in by_symbol],
        )))

    hold = attribution.get("hold_time") or {}
    if hold.get("buckets"):
        def _dur(secs: Any) -> str:
            try:
                secs = float(secs)
            except (TypeError, ValueError):
                return "—"
            if secs < 3600:
                return f"{secs / 60:.0f} min"
            if secs < 86400:
                return f"{secs / 3600:.1f} h"
            return f"{secs / 86400:.1f} d"

        inner = _table(
            ["Hold duration", "Trades", "Wins", "Realized"],
            [[_esc(b.get("bucket")), _esc(b.get("n", 0)),
              _esc(b.get("wins", 0)), _money_cell(b.get("realized"))]
             for b in hold["buckets"]],
        )
        inner += (
            f"<p>Average hold {_esc(_dur(hold.get('avg_hold_s')))}"
            f" · median {_esc(_dur(hold.get('median_hold_s')))}</p>"
        )
        out.append(_section("P&L by hold time", inner))

    winners = deep.get("winners") or []
    losers = deep.get("losers") or []
    if winners or losers:
        cards: list[str] = []
        for title, rows in (("Biggest winners", winners),
                            ("Biggest losers", losers)):
            for r in rows:
                expl = r.get("explanation")
                cards.append(
                    "<div class='tradecard'>"
                    f"<div class='tc-head'>{_esc(r.get('side') or '')} "
                    f"{_esc(r.get('symbol') or '')} "
                    f"{_money_cell(r.get('pnl'))}"
                    f"<span class='muted'> · {_esc(r.get('strategy_id') or '')}"
                    f" · {_esc(r.get('reason') or '')}</span></div>"
                    + (f"<div class='tc-body'>{_esc(expl)}</div>" if expl else "")
                    + "</div>"
                )
        out.append(_section("Biggest winners & losers — and why",
                            "".join(cards)))

    rvb = deep.get("realized_vs_backtest") or []
    if rvb:
        out.append(_section("Realized vs backtest (honesty check)", _table(
            ["Strategy", "Backtest Sharpe", "Realized Sharpe", "Ratio",
             "Verdict"],
            [[_esc(r.get("strategy_id")),
              _esc(f"{r['backtest_sharpe']:.2f}"
                   if isinstance(r.get("backtest_sharpe"), (int, float))
                   else "—"),
              _esc(f"{r['realized_sharpe']:.2f}"
                   if isinstance(r.get("realized_sharpe"), (int, float))
                   else "—"),
              _esc(f"{r['ratio']:.2f}"
                   if isinstance(r.get("ratio"), (int, float)) else "—"),
              _esc(r.get("verdict") or "")] for r in rvb],
        )))

    conv = deep.get("conviction") or []
    if conv:
        rows = []
        for r in conv:
            trans = r.get("transitions") or []
            trans_txt = (
                "; ".join(
                    f"{t.get('from')}→{t.get('to')}"
                    f" ({str(t.get('ts') or '')[:10]})" for t in trans
                ) or "no change this period"
            )
            rows.append([_esc(r.get("strategy_id")), _esc(r.get("status")),
                         _esc(r.get("n", 0)), _esc(trans_txt)])
        out.append(_section("Conviction status (who holds capital)", _table(
            ["Strategy", "Status", "Sample n", "Transitions"], rows,
        )))

    slip = deep.get("slippage") or []
    if slip:
        out.append(_section("Slippage by symbol", _table(
            ["Symbol", "Trades", "Avg |slippage| (bps)"],
            [[_esc(r.get("symbol")), _esc(r.get("n", 0)),
              _esc(f"{float(r.get('avg_abs_bps') or 0):.1f}")]
             for r in slip],
        )))

    # P.98 B3 — per-strategy designed turnover vs realized cost, from the
    # latest track-record snapshot. Every cell is a persisted aggregate or
    # "—"; the note explains the 100%-per-hold-month construction.
    tc = deep.get("turnover_cost") or []
    if tc:
        def _num(v: Any, fmt: str) -> str:
            return _esc(format(float(v), fmt)) if isinstance(v, (int, float)) else "—"

        def _hold_pair(r: dict) -> str:
            # P.98 review2 [C11] — the designed horizon next to the ceiling a
            # NEW position gets; "—" for an unknown half, never a guess.
            reg = r.get("registered_hold_days")
            applied = r.get("applied_hold_cap_days")
            if not isinstance(reg, (int, float)) or isinstance(reg, bool):
                return "—"
            applied_txt = (
                f"{float(applied):g} d"
                if isinstance(applied, (int, float)) and not isinstance(applied, bool)
                else "—"
            )
            txt = f"{float(reg):g} d / {applied_txt}"
            if r.get("hold_truncated") is True:
                txt += " (CAPPED)"
            return _esc(txt)

        tc_rows = []
        for r in tc:
            slip_src = r.get("slippage_source")
            slip_txt = _num(r.get("realized_slippage_bps_round_trip_p50"), ".1f")
            if slip_txt != "—" and slip_src == "one_way_slippage_bps":
                slip_txt += " (one-way)"
            cost_txt = _num(r.get("realized_cost_pct_of_gross"), ".1f")
            if cost_txt != "—":
                cost_txt += f"% ({_esc(r.get('cost_source') or '')})"
            tc_rows.append([
                _esc(r.get("strategy_id")),
                _esc(r.get("n_closed") if r.get("n_closed") is not None else "—"),
                _num(r.get("round_trips_per_month"), ".1f"),
                _num(r.get("avg_hold_days"), ".2f"),
                _num(r.get("one_sided_monthly_turnover_pct"), ".0f")
                + ("%" if isinstance(
                    r.get("one_sided_monthly_turnover_pct"), (int, float)
                ) else ""),
                slip_txt,
                cost_txt,
                _hold_pair(r),
            ])
        inner = _table(
            ["Strategy", "Closed", "Round trips / month", "Avg hold (days)",
             "One-sided turnover / month", "Slippage p50 (bps, round trip)",
             "Realized cost % of gross wins", "Designed hold / applied cap"],
            tc_rows,
        )
        if any(
            isinstance(r.get("registered_hold_days"), (int, float)) for r in tc
        ):
            inner += (
                "<p class='muted'>Avg hold is the realized average of closed "
                "trades. Designed / applied compares the strategy's registered "
                "holding horizon with the ceiling a NEW position gets under the "
                "hold setting in force when this report was generated; CAPPED "
                "means that ceiling is shorter than the design.</p>"
            )
        note = next((r.get("note") for r in tc if r.get("note")), None)
        if note:
            inner += f"<p class='muted'>{_esc(note)}</p>"
        out.append(_section("Designed turnover vs realized cost", inner))

    stats_rows = deep.get("stats") or []
    if stats_rows:
        from app.modules.reports.report_charts import sparkline_svg

        rows = []
        for r in stats_rows:
            spark = sparkline_svg(r.get("rolling_sharpe") or []) or ""
            rows.append([
                _esc(r.get("strategy_id")), _esc(r.get("n_trades", 0)),
                _esc(f"{float(r.get('psr') or 0):.2f}"),
                _esc(r.get("psr_verdict") or ""),
                _esc(f"[{float(r.get('sharpe_ci_low') or 0):.2f},"
                     f" {float(r.get('sharpe_ci_high') or 0):.2f}]"),
                _esc(r.get("capm_verdict") or ""),
                spark,
            ])
        out.append(_section(
            "Statistical battery (is it luck?)",
            _table(["Strategy", "n", "PSR", "PSR verdict", "Sharpe 95% CI",
                    "CAPM verdict", "Rolling Sharpe"], rows),
        ))
        # P.94 — the significance tests build_report also returns.
        out.append(render_stats_extras(
            stats_rows, section=_section, table=_table, esc=_esc,
        ))

    # P.94 — day-by-day activity, cost/edge waterfall, drawdown, hold-time
    # and hour distributions, sleeve correlation, and the operational
    # ledger. All from data the pipeline already computed or stored.
    out.append(render_p94_sections(
        deep,
        section=_section,
        table=_table,
        esc=_esc,
        money=_fmt_money,
        money_cell=_money_cell,
    ))

    return "".join(out)


def _render_projections(strategies: list[dict[str, Any]]) -> str:
    """P.83 — the capital-tier projections the generator has ALWAYS
    computed but the old template never rendered."""
    rows: list[list[str]] = []
    for s in strategies:
        for pr in s.get("projections") or []:
            rows.append([
                _esc(s.get("strategy_id")),
                _fmt_money(pr.get("capital")),
                _money_cell(pr.get("projected_pnl")),
                _esc(f"{float(pr.get('cost_drag_bps') or 0):.1f}"),
                _fmt_money(pr.get("cost_drag_dollars")),
            ])
    if not rows:
        return ""
    return _section("Projections by capital tier", _table(
        ["Strategy", "Capital", "Projected P&L", "Cost drag (bps)",
         "Cost drag ($)"], rows,
    ))


# P.72 — the TRA Trading mark, inlined so report HTML stays fully
# self-contained (zero external assets). Canonical 32-unit-grid geometry —
# keep in sync with frontend/public/favicon.svg + scripts/gen_logo_assets.py.
_BRAND_MARK_SVG = (
    '<svg width="22" height="22" viewBox="0 0 32 32" role="img" '
    'aria-label="TRA Trading logo" style="flex-shrink:0;">'
    '<rect width="32" height="32" rx="5" fill="#0a0a0a"/>'
    '<path d="M4 26 L13 19 L19 21 L28 6" stroke="#f5a623" stroke-width="2" '
    'fill="none" stroke-linecap="round" stroke-linejoin="round"/>'
    '<path d="M28 6 L27.5 10.6 L24.2 8.6 Z" fill="#f5a623"/>'
    '<rect x="6.75" y="16" width="1.5" height="11" rx="0.75" fill="#4ad6ff"/>'
    '<rect x="15.25" y="10" width="1.5" height="12" rx="0.75" fill="#4ad6ff"/>'
    '<rect x="23.75" y="3" width="1.5" height="13" rx="0.75" fill="#2ecc71"/>'
    '<rect x="5" y="18" width="5" height="7" rx="1" fill="#4ad6ff"/>'
    '<rect x="13.5" y="12" width="5" height="8" rx="1" fill="#4ad6ff"/>'
    '<rect x="22" y="5" width="5" height="9" rx="1" fill="#2ecc71"/>'
    "</svg>"
)


# P.94 — the report stylesheet now lives in _p94_css (print-first).
from app.modules.reports._p94_css import CSS as _CSS  # noqa: E402
from app.modules.reports._p94_render import (  # noqa: E402
    render_p94_sections,
    render_stats_extras,
)



def _render_reconciliation(recon: dict[str, Any] | None) -> str:
    """P.96 C3 — the section that makes the headline reconcile.

    Renders the period's account drift, what THIS bot realized, and the
    remainder as an explicitly-labelled RESIDUAL — never as a measured
    foreign P&L (we do not hold those fills; a number for them would be
    an invention)."""
    if not recon:
        return ""
    rows: list[list[str]] = []
    if recon.get("account_drift") is not None:
        rows.append([
            "Account change over the period",
            f"{_esc(_fmt_money(recon.get('start_equity')))} → "
            f"{_esc(_fmt_money(recon.get('end_equity')))}",
            _fmt_money(recon.get("account_drift")),
        ])
    rows.append([
        "Realized by THIS bot (its own closed trades)", "",
        _fmt_money(recon.get("realized_by_bot")),
    ])
    if recon.get("unattributed_residual") is not None:
        rows.append([
            "Unattributed residual", "",
            _fmt_money(recon.get("unattributed_residual")),
        ])
    inner = _table(["", "Detail", "Amount"], rows)
    note = recon.get("residual_note") or recon.get("note")
    if note:
        inner += f"<p class='muted'>{_esc(note)}</p>"
    return _section("Where the account moved (reconciliation)", inner)


def _digest_kpis(
    d: dict[str, Any], *, lead_label: str
) -> list[tuple[str, str, str]]:
    """KPI rows for a digest-shaped dict (the daily payload, or the P.96
    `payload["account"]` block — one formatter so the two can never
    drift)."""
    kpis: list[tuple[str, str, str]] = []
    tp = d.get("total_pnl")
    kpis.append((lead_label, _fmt_money(tp),
                 "pos" if (tp or 0) >= 0 else "neg"))
    kpis.append(("Trades", _esc(d.get("trades", 0)), ""))
    if d.get("win_rate") is not None:
        kpis.append(("Win rate", _fmt_pct(d.get("win_rate")), ""))
    if d.get("profit_factor") is not None:
        kpis.append(("Profit factor",
                     f"{float(d.get('profit_factor') or 0):.2f}", ""))
    # P.83 — the digest fields the old template threw away.
    if d.get("best_win") is not None:
        kpis.append(("Best win", _fmt_money(d.get("best_win")), "pos"))
    if d.get("worst_loss") is not None:
        kpis.append(("Worst loss", _fmt_money(d.get("worst_loss")), "neg"))
    if d.get("avg_win") is not None:
        kpis.append(("Avg win / loss",
                     f"{_fmt_money(d.get('avg_win'))} / "
                     f"{_fmt_money(d.get('avg_loss'))}", ""))
    if d.get("avg_slippage") is not None:
        kpis.append(("Avg slippage",
                     f"{float(d.get('avg_slippage') or 0):.1f} bps", ""))
    return kpis


def render_html(
    *,
    cadence: str,
    period_label: str,
    payload: dict[str, Any],
    narrative_md: str | None = None,
    generated_at: datetime | None = None,
) -> str:
    """Render a report payload to a self-contained HTML string.

    `payload` is the dict from `generate_baseline_report` (baseline
    cadences) OR a daily-digest dict. Both are handled defensively —
    any missing key just renders blank/—.
    """
    cadence = cadence.lower()
    human = CADENCES.get(cadence, cadence.title())
    gen = generated_at or datetime.now(UTC)
    agg = payload.get("aggregate") or {}
    strategies = payload.get("strategies") or []
    # P.83 — the FULL-DEPTH sections (tolerant of absence: pre-P.83
    # payloads and test fixtures render exactly as before).
    deep = payload.get("deep") or {}
    deep_summary = (deep.get("attribution") or {}).get("summary") or {}

    # KPI strip — works for baseline payloads, daily digests, and the
    # P.96 account-first periodic shape.
    #
    # P.96 C1/C2 — when `payload["account"]` is present (periodic reports
    # generated after the fix), the REAL account leads: the KPI strip is
    # built from the account digest, and the baseline aggregate + strategy
    # table + projections render further down inside an explicitly-
    # labelled VALIDATION BOOK section. Before this, every periodic report
    # headlined "Book P&L @ $50k" — a VIRTUAL book — under a title that
    # read like the operator's account (their week showed 3 real trades at
    # -$1,139.99 while the weekly said -$4.10). Old payloads (no "account"
    # key) render exactly as before.
    account = payload.get("account") or {}

    # The baseline aggregate's KPI row — built whenever an aggregate
    # exists, because it is needed either as the headline (old payloads)
    # or inside the labelled validation-book section (account-first).
    agg_kpis: list[tuple[str, str, str]] = []
    if "aggregate" in payload:
        total = agg.get("diversified_book_pnl_at_50k_total")
        agg_kpis.append((
            "Book P&L @ $50k", _fmt_money(total),
            "pos" if (total or 0) >= 0 else "neg",
        ))
        agg_kpis.append(("Strategies +",
                         f"{agg.get('n_strategies_positive', 0)}"
                         f" / {agg.get('n_strategies_total', 0)}", ""))
        if agg.get("best_strategy"):
            agg_kpis.append(("Best", _esc(agg.get("best_strategy")), "pos"))
        if agg.get("worst_strategy"):
            agg_kpis.append(("Worst", _esc(agg.get("worst_strategy")), "neg"))
        # P.83 — the deep attribution's honest cost/edge KPIs. Under the
        # account-first shape the deep sections describe the ACCOUNT, so
        # these belong with the headline strip, not the validation book.
        if deep_summary and account:
            pass  # appended to the account strip below
        elif deep_summary:
            net = deep_summary.get("net_pnl")
            if net is not None:
                agg_kpis.append(("Net after costs", _fmt_money(net),
                                 "pos" if (net or 0) >= 0 else "neg"))
            ec = deep_summary.get("edge_capture_pct")
            if ec is not None:
                agg_kpis.append(("Edge capture", _fmt_pct(ec), ""))
            pf = deep_summary.get("profit_factor")
            if pf is not None:
                agg_kpis.append(("Profit factor", f"{float(pf or 0):.2f}", ""))

    kpis: list[tuple[str, str, str]] = []
    if account:
        kpis.extend(_digest_kpis(account, lead_label="Account P&L"))
        if deep_summary:
            net = deep_summary.get("net_pnl")
            if net is not None:
                kpis.append(("Net after costs", _fmt_money(net),
                             "pos" if (net or 0) >= 0 else "neg"))
    elif agg_kpis:
        kpis = agg_kpis
    else:
        # Daily digest shape.
        kpis.extend(_digest_kpis(payload, lead_label="Total P&L"))

    kpi_html = "".join(
        f"<div class='kpi'><div class='label'>{_esc(lbl)}</div>"
        f"<div class='val {cls}'>{val}</div></div>"
        for (lbl, val, cls) in kpis
    )

    # Per-strategy table (baseline cadences only).
    table_html = ""
    if strategies:
        rows = []
        for s in strategies:
            pnl = s.get("realized_pnl_sleeve")
            cls = "pos" if (pnl or 0) >= 0 else "neg"
            rows.append(
                "<tr>"
                f"<td>{_esc(s.get('strategy_id'))}</td>"
                f"<td>{_esc(s.get('n_trades', 0))}</td>"
                f"<td>{_fmt_pct(s.get('win_rate'))}</td>"
                f"<td class='{cls}'>{_fmt_money(pnl)}</td>"
                f"<td>{_esc(s.get('sharpe_observed') if s.get('sharpe_observed') is not None else '—')}</td>"
                f"<td>{_fmt_pct(s.get('max_drawdown_pct'))}</td>"
                "</tr>"
            )
        table_html = (
            "<table><thead><tr>"
            "<th>Strategy</th><th>Trades</th><th>Win rate</th>"
            "<th>P&L (sleeve)</th><th>Sharpe</th><th>Max DD</th>"
            "</tr></thead><tbody>"
            + "".join(rows)
            + "</tbody></table>"
        )

    period_start = payload.get("period_start") or payload.get("week_start") or ""
    period_end = payload.get("period_end") or payload.get("week_end") or ""
    window = (
        f"{_esc(period_start)} → {_esc(period_end)}"
        if period_start or period_end
        else _esc(period_label)
    )

    # P.83 — narrative: the deterministic keyless narrative leads; an
    # Anthropic narrative (when present) appends as an analyst note. The
    # old behavior ("No narrative generated") only remains when NEITHER
    # exists (pre-P.83 payloads / fixtures).
    auto_narr = deep.get("narrative_auto")
    ai_narr = narrative_md or payload.get("narrative_md")
    if auto_narr:
        narrative_html = _markdown_to_html(auto_narr)
        if ai_narr:
            narrative_html += (
                "<p class='muted' style='margin-top:14px;'>"
                "<strong>Analyst note (AI)</strong></p>"
                + _markdown_to_html(ai_narr)
            )
    else:
        narrative_html = _markdown_to_html(ai_narr)

    # P.83 — daily-digest extras: top signal tags (payload-level; the
    # deep attribution covers exit reasons + hours).
    tags_html = ""
    top_tags = payload.get("top_tags") or []
    if top_tags:
        tags_html = _section("Top signal tags", _table(
            ["Tag", "Trades"],
            [[_esc(t[0] if isinstance(t, (list, tuple)) else t),
              _esc(t[1] if isinstance(t, (list, tuple)) and len(t) > 1 else "")]
             for t in top_tags],
        ))

    projections_html = _render_projections(strategies)
    deep_html = _render_deep(deep, cadence)
    recon_html = _render_reconciliation(deep.get("account_reconciliation"))

    # P.96 review — a FAILED account section is not the same thing as an
    # old-format payload: without this notice the file silently rendered
    # the pre-P.96 baseline-headline shape and nothing in it said the
    # real-account figures were missing. (Old payloads carry neither
    # "account" nor "account_error" and render exactly as before.)
    account_error_html = ""
    if not account and payload.get("account_error"):
        account_error_html = (
            "<p class='muted' style='border:1px solid currentColor;"
            "padding:8px 10px;'>⚠ The real-account section could not be "
            "built for this file ("
            + _esc(str(payload.get("account_error")))
            + "). The figures below describe the VALIDATION BOOK (virtual "
            "money), not your account — regenerate this report once the "
            "underlying error is resolved.</p>"
        )

    # P.96 C2 — account-first shape: the strategy table + projections (a
    # VIRTUAL book) move into one explicitly-labelled section at the
    # bottom, so nothing sleeve-sized can be mistaken for the account.
    validation_html = ""
    if account:
        agg_kpi_html = "".join(
            f"<div class='kpi'><div class='label'>{_esc(lbl)}</div>"
            f"<div class='val {cls}'>{val}</div></div>"
            for (lbl, val, cls) in agg_kpis
        )
        validation_html = (
            "<h2 class='sect'>VALIDATION BOOK — virtual money, "
            "NOT your account</h2>"
            "<p class='muted'>Every strategy shadow-trades a $10,000 "
            "VIRTUAL sleeve in parallel to prove or disprove its edge "
            "before it may hold real capital. Nothing in this section is "
            "your account.</p>"
            + (f"<div class='kpis'>{agg_kpi_html}</div>" if agg_kpi_html
               else "")
            + table_html
            + projections_html
        )
        table_html = ""
        projections_html = ""

    if account:
        footer_text = (
            "The headline figures above are your ACCOUNT's closed trades "
            "for the period; the validation-book section is virtual. Past "
            "performance is not indicative of future results."
        )
    else:
        footer_text = (
            "Figures are sleeve-sized ($10k virtual book per strategy) "
            "realized outcomes plus capacity-aware projections. Past "
            "performance is not indicative of future results."
        )

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TRA {human} Report — {_esc(period_label)}</title>
<style>{_CSS}</style></head>
<body><div class="wrap">
<header>
  <h1 style="display:flex;align-items:center;gap:10px;">{_BRAND_MARK_SVG}TRA Trading — {human} Report</h1>
  <div class="sub">{_esc(period_label)} &nbsp;·&nbsp; {window}</div>
</header>
<div class="kpis">{kpi_html}</div>
{account_error_html}
{recon_html}
<div class="narrative">{narrative_html}</div>
{table_html}
{projections_html}
{deep_html}
{tags_html}
{validation_html}
<footer>
  Generated {_esc(gen.strftime("%Y-%m-%d %H:%M UTC"))} by TRA Trading.
  {footer_text}
</footer>
</div></body></html>"""


def _safe_label(period_label: str) -> str:
    """Filesystem-safe period label."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", period_label).strip("-") or "report"


def write_report_file(
    *,
    cadence: str,
    period_label: str,
    html_str: str,
    output_root: Path | None = None,
) -> Path:
    """Write the rendered HTML to
    `<reports_output_dir>/<cadence>/<cadence>_<label>.html` and return
    the Path. Overwrites idempotently (re-running the same period
    replaces the file)."""
    cadence = cadence.lower()
    root = output_root or paths.reports_output_dir()
    sub = root / cadence
    sub.mkdir(parents=True, exist_ok=True)
    out = sub / f"{cadence}_{_safe_label(period_label)}.html"
    out.write_text(html_str, encoding="utf-8")
    log.info(
        "reports.file_written",
        cadence=cadence,
        period_label=period_label,
        path=str(out),
    )
    return out


def render_and_write(
    *,
    cadence: str,
    period_label: str,
    payload: dict[str, Any],
    narrative_md: str | None = None,
    output_root: Path | None = None,
    generated_at: datetime | None = None,
) -> Path:
    """Convenience: render + write in one call. Returns the file Path."""
    html_str = render_html(
        cadence=cadence,
        period_label=period_label,
        payload=payload,
        narrative_md=narrative_md,
        generated_at=generated_at,
    )
    return write_report_file(
        cadence=cadence,
        period_label=period_label,
        html_str=html_str,
        output_root=output_root,
    )


__all__ = [
    "CADENCES",
    "render_html",
    "write_report_file",
    "render_and_write",
]
