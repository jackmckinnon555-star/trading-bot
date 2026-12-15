"""P.94 — renderers for the sections built from previously-discarded data.

Kept in its own module so the writer's existing ``_render_deep`` stays
readable and its pinned tests keep passing untouched: this appends, it
never rewrites.

Every helper is passed the writer's own ``_section`` / ``_table`` /
``_esc`` / ``_fmt_money`` callables rather than importing them, so there
is exactly one definition of "how a report section looks".
"""
from __future__ import annotations

from typing import Any, Callable


def render_p94_sections(
    deep: dict[str, Any],
    *,
    section: Callable[..., str],
    table: Callable[..., str],
    esc: Callable[[Any], str],
    money: Callable[[Any], str],
    money_cell: Callable[[Any], str],
) -> str:
    """Render every P.94 section that is present in ``deep``."""
    out: list[str] = []

    # ── activity: the daily series that was computed and never drawn ──
    if deep.get("daily_pnl_svg") or deep.get("cumulative_svg"):
        body = []
        if deep.get("daily_pnl_svg"):
            body.append(f"<div class='chart'>{deep['daily_pnl_svg']}</div>")
        if deep.get("cumulative_svg"):
            body.append(f"<div class='chart'>{deep['cumulative_svg']}</div>")
        n = deep.get("daily_series_n")
        if n:
            body.append(
                f"<p class='note'>{esc(n)} calendar day(s) spanned. Days with no "
                "closed trades - weekends, market holidays, and quiet days "
                "alike - are shown as gaps at zero rather than skipped, so "
                "the axis does not overstate how continuously the bot "
                "traded.</p>"
            )
        out.append(section("Day by day", "".join(body)))

    # ── where the money went: gross → costs → net ──
    cs = deep.get("cost_summary") or {}
    if deep.get("cost_waterfall_svg") or cs:
        body = []
        if deep.get("cost_waterfall_svg"):
            body.append(f"<div class='chart'>{deep['cost_waterfall_svg']}</div>")
        rows = []
        if cs.get("gross_pnl") is not None:
            rows.append(["Gross P&L (before friction)", money_cell(cs["gross_pnl"])])
        if cs.get("total_costs") is not None:
            rows.append(["Total costs (fees + slippage)", money(cs["total_costs"])])
        if cs.get("net_pnl") is not None:
            rows.append(["Net P&L", money_cell(cs["net_pnl"])])
        if cs.get("cost_share_pct") is not None:
            rows.append(["Costs as share of gross", f"{esc(cs['cost_share_pct'])}%"])
        if cs.get("expected_edge_total") is not None:
            rows.append(["Expected edge (modelled)", money(cs["expected_edge_total"])])
        if cs.get("cost_drag_bps_avg") is not None:
            try:
                drag = f"{float(cs['cost_drag_bps_avg']):.1f} bps"
            except (TypeError, ValueError):
                drag = str(cs["cost_drag_bps_avg"])
            rows.append(["Average cost drag", esc(drag)])
        if cs.get("avg_win") is not None:
            rows.append(["Average win", money_cell(cs["avg_win"])])
        if cs.get("avg_loss") is not None:
            rows.append(["Average loss", money_cell(cs["avg_loss"])])
        if cs.get("n_open") is not None:
            rows.append(["Open at period end", esc(cs["n_open"])])
        if cs.get("unrealized_pnl") is not None:
            rows.append(["Unrealized on those", money_cell(cs["unrealized_pnl"])])
        if rows:
            body.append(table(["", "Value"], rows))
        out.append(section("Cost and edge", "".join(body)))

    # ── drawdown ──
    if deep.get("underwater_svg"):
        out.append(
            section(
                "Drawdown from peak",
                f"<div class='chart'>{deep['underwater_svg']}</div>"
                "<p class='note'>Percent below the running high-water mark, "
                "derived from the same equity snapshots as the curve above.</p>",
            )
        )

    # ── hold time ──
    if deep.get("hold_time_svg"):
        out.append(
            section(
                "How long trades were held",
                f"<div class='chart'>{deep['hold_time_svg']}</div>",
            )
        )
    # ── diversification ──
    if deep.get("correlation_svg"):
        body = [f"<div class='chart'>{deep['correlation_svg']}</div>"]
        worst = deep.get("correlation_worst")
        if worst:
            rho = worst.get("rho")
            hot = isinstance(rho, (int, float)) and rho >= 0.7
            body.append(
                f"<p class='note'>Most correlated pair: "
                f"<strong>{esc(worst.get('a'))}</strong> and "
                f"<strong>{esc(worst.get('b'))}</strong> at "
                f"<span class='badge{' warn' if hot else ''}'>"
                f"rho {esc(rho)}</span>"
                + (
                    f" over {esc(worst['n_days'])} day(s) both traded"
                    if worst.get("n_days")
                    else ""
                )
                + ". "
                + (
                    "Sleeves that move together are not diversified — they "
                    "concentrate risk rather than spreading it."
                    if hot
                    else "Low pairwise correlation is what diversification "
                    "is supposed to look like."
                )
                + "</p>"
            )
        out.append(section("Do the sleeves diversify?", "".join(body)))

    # ── what broke ──
    inc = deep.get("incidents") or []
    if inc:
        rows = [
            [
                esc(r.get("action")),
                esc(r.get("severity")),
                esc(r.get("count")),
                esc(r.get("status")),
                esc(r.get("last_seen") or ""),
            ]
            for r in inc
        ]
        out.append(
            section(
                "What broke this period",
                table(
                    ["Incident", "Severity", "Times", "Status", "Last seen"], rows
                )
                + "<p class='note'>From the incident ledger. A recurring "
                "fingerprint is counted, not re-listed, so "
                "<em>Times</em> is how often the same failure came back.</p>",
            )
        )

    br = deep.get("risk_breaches") or []
    if br:
        rows = [
            [
                esc(r.get("breach_type")),
                esc(r.get("tier") or ""),
                esc(r.get("limit_value")),
                esc(r.get("current_value")),
                esc(r.get("action_taken") or ""),
                esc(r.get("ts") or ""),
            ]
            for r in br
        ]
        out.append(
            section(
                "Risk limits hit",
                table(
                    ["Breach", "Tier", "Limit", "Actual", "Action", "When"],
                    rows,
                ),
            )
        )

    return "".join(out)


def render_stats_extras(rows: list[dict[str, Any]], *, section, table, esc) -> str:
    """The significance tests the flattening step used to discard."""
    have = [
        r
        for r in rows
        if any(k in r for k in ("wilcoxon", "ljung_box", "jarque_bera"))
    ]
    if not have:
        return ""
    trows = []
    for r in have:
        def verdict(key: str) -> str:
            d = r.get(key) or {}
            v = d.get("verdict")
            p = d.get("p_value")
            if v is None and p is None:
                return "—"
            ptxt = f" (p={float(p):.3f})" if isinstance(p, (int, float)) else ""
            return f"{esc(v or '')}{esc(ptxt)}"

        alpha_p = r.get("capm_alpha_p")
        trows.append(
            [
                esc(r.get("strategy_id")),
                esc(r.get("n_trades", 0)),
                verdict("wilcoxon"),
                verdict("ljung_box"),
                verdict("jarque_bera"),
                (
                    f"{float(alpha_p):.3f}"
                    if isinstance(alpha_p, (int, float))
                    else "—"
                ),
            ]
        )
    body = table(
        [
            "Strategy",
            "n",
            "Median > 0? (Wilcoxon)",
            "Streaky? (Ljung-Box)",
            "Fat tails? (Jarque-Bera)",
            "CAPM alpha p",
        ],
        trows,
    )
    # Each rolling-Sharpe chart is captioned with WHOSE record it is and
    # how many trades it rests on - an uncaptioned Sharpe curve in a
    # multi-strategy report is unattributable, and the honesty rule is
    # that n travels with every Sharpe.
    charts = "".join(
        (
            f"<p class='note' style='margin-bottom:2px'>"
            f"Rolling Sharpe - <strong>{esc(r.get('strategy_id') or 'unknown')}"
            f"</strong> (n={esc(r.get('n_trades', 0))} closed trades)</p>"
            f"<div class='chart'>{r['rolling_sharpe_svg']}</div>"
        )
        for r in have
        if r.get("rolling_sharpe_svg")
    )
    note = (
        "<p class='note'>These are the tests that say whether a track "
        "record is distinguishable from luck. A Sharpe ratio on its own "
        "cannot answer that; these can, and they were already being "
        "computed for every long-cadence report.</p>"
    )
    return section("Significance tests", body + charts + note)
