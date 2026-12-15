"""P.83 — pure-Python inline-SVG charts for the report HTML files.

Reports are SELF-CONTAINED single-file HTML: the pinned writer test
asserts ``"src="``, ``"<link"``, and ``"http://"`` never appear in the
output. Consequently every chart here is inline ``<svg>`` markup with
NO ``xmlns`` attribute — an SVG element embedded in an HTML document is
namespaced by the HTML parser itself, so the declaration (whose value
contains ``http://``) is unnecessary; the report's existing brand mark
relies on the same rule.

Zero dependencies. All text goes through ``html.escape``. Colors are
hardcoded to the report CSS's pos/neg palette so a saved/emailed file
renders identically everywhere.
"""
from __future__ import annotations

import html
from collections.abc import Sequence

_POS = "#0a8f3c"
_NEG = "#d13438"
_LINE = "#0a84ff"
_GRID = "#8a929c"
_FILL_OPACITY = "0.12"


def _fmt(fmt: str, v: float) -> str:
    try:
        return fmt.format(v)
    except (ValueError, IndexError):
        return f"{v:,.2f}"


def equity_curve_svg(
    points: Sequence[tuple[str, float]],
    *,
    width: int = 860,
    height: int = 220,
    label: str = "Equity",
    value_fmt: str = "${:,.0f}",
) -> str | None:
    """Filled polyline of (timestamp/date label, value) points, with
    first/last/min/max annotations and a dotted baseline at the first
    value. Returns None for fewer than 2 points (caller omits the
    section)."""
    if len(points) < 2:
        return None
    vals = [float(v) for _, v in points]
    vmin, vmax = min(vals), max(vals)
    span = (vmax - vmin) or 1.0
    pad_x, pad_top, pad_bot = 8, 18, 22
    plot_w = width - 2 * pad_x
    plot_h = height - pad_top - pad_bot

    def x(i: int) -> float:
        return pad_x + plot_w * (i / (len(vals) - 1))

    def y(v: float) -> float:
        return pad_top + plot_h * (1.0 - (v - vmin) / span)

    pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(vals))
    area = (
        f"{pad_x:.1f},{pad_top + plot_h:.1f} {pts} "
        f"{pad_x + plot_w:.1f},{pad_top + plot_h:.1f}"
    )
    base_y = y(vals[0])
    first_lbl = html.escape(str(points[0][0]))
    last_lbl = html.escape(str(points[-1][0]))
    rising = vals[-1] >= vals[0]
    color = _POS if rising else _NEG
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}"'
        f' role="img" aria-label="{html.escape(label)} chart">'
        f'<polygon points="{area}" fill="{color}"'
        f' fill-opacity="{_FILL_OPACITY}" stroke="none"/>'
        f'<line x1="{pad_x}" y1="{base_y:.1f}" x2="{pad_x + plot_w}"'
        f' y2="{base_y:.1f}" stroke="{_GRID}" stroke-width="1"'
        f' stroke-dasharray="4 4" opacity="0.6"/>'
        f'<polyline points="{pts}" fill="none" stroke="{color}"'
        f' stroke-width="2" stroke-linejoin="round"/>'
        f'<text x="{pad_x}" y="12" font-size="11" fill="{_GRID}">'
        f"{html.escape(label)} — high {html.escape(_fmt(value_fmt, vmax))}"
        f" · low {html.escape(_fmt(value_fmt, vmin))}</text>"
        f'<text x="{pad_x}" y="{height - 6}" font-size="11"'
        f' fill="{_GRID}">{first_lbl}'
        f" ({html.escape(_fmt(value_fmt, vals[0]))})</text>"
        f'<text x="{pad_x + plot_w}" y="{height - 6}" font-size="11"'
        f' fill="{_GRID}" text-anchor="end">{last_lbl}'
        f" ({html.escape(_fmt(value_fmt, vals[-1]))})</text>"
        f"</svg>"
    )


def hbar_svg(
    rows: Sequence[tuple[str, float]],
    *,
    width: int = 860,
    row_h: int = 26,
    value_fmt: str = "${:,.2f}",
    label_w: int = 190,
) -> str | None:
    """Horizontal bar chart — one row per (label, value); positives green,
    negatives red, zero-axis positioned by the data range. None for empty
    input."""
    if not rows:
        return None
    vals = [float(v) for _, v in rows]
    vmax = max(max(vals), 0.0)
    vmin = min(min(vals), 0.0)
    span = (vmax - vmin) or 1.0
    bar_area = width - label_w - 96  # room for the value text on the right
    zero_x = label_w + bar_area * (0.0 - vmin) / span
    height = row_h * len(rows) + 8
    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}"'
        f' role="img" aria-label="Bar chart">'
    ]
    parts.append(
        f'<line x1="{zero_x:.1f}" y1="0" x2="{zero_x:.1f}" y2="{height}"'
        f' stroke="{_GRID}" stroke-width="1" opacity="0.5"/>'
    )
    for i, (lbl, v) in enumerate(rows):
        v = float(v)
        cy = i * row_h + 4
        bar_w = abs(v) / span * bar_area
        bx = zero_x if v >= 0 else zero_x - bar_w
        color = _POS if v >= 0 else _NEG
        text_y = cy + row_h - 12
        parts.append(
            f'<text x="{label_w - 8}" y="{text_y}" font-size="12"'
            f' text-anchor="end" fill="currentColor">'
            f"{html.escape(str(lbl))}</text>"
            f'<rect x="{bx:.1f}" y="{cy}" width="{max(bar_w, 1.0):.1f}"'
            f' height="{row_h - 10}" rx="3" fill="{color}"/>'
        )
        val_x = zero_x + bar_w + 6 if v >= 0 else zero_x + 6
        parts.append(
            f'<text x="{val_x:.1f}" y="{text_y}" font-size="12"'
            f' fill="{color}">{html.escape(_fmt(value_fmt, v))}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def sparkline_svg(
    values: Sequence[float],
    *,
    width: int = 240,
    height: int = 40,
) -> str | None:
    """Tiny unadorned polyline (rolling-Sharpe cells). None for < 2
    points."""
    if len(values) < 2:
        return None
    vals = [float(v) for v in values]
    vmin, vmax = min(vals), max(vals)
    span = (vmax - vmin) or 1.0
    pad = 3
    pw, ph = width - 2 * pad, height - 2 * pad

    def x(i: int) -> float:
        return pad + pw * (i / (len(vals) - 1))

    def y(v: float) -> float:
        return pad + ph * (1.0 - (v - vmin) / span)

    pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(vals))
    color = _POS if vals[-1] >= vals[0] else _NEG
    return (
        f'<svg viewBox="0 0 {width} {height}" width="{width}"'
        f' height="{height}" role="img" aria-label="sparkline">'
        f'<polyline points="{pts}" fill="none" stroke="{color}"'
        f' stroke-width="1.5"/></svg>'
    )


# ─────────────────────────────────────────────────────────────────────────
# P.94 — additional primitives.
#
# Same contract as everything above: inline <svg> with NO xmlns, every
# label through html.escape, `currentColor` for chrome text so the chart
# tracks the report's light/dark body colour, and None returned whenever
# there is not enough data to draw something honest.
# ─────────────────────────────────────────────────────────────────────────

_MUTED = "#8a929c"
_EDGE = "#0a84ff"
_COST = "#b06a00"


def bar_series_svg(
    points: Sequence[tuple[str, float]],
    *,
    width: int = 860,
    height: int = 200,
    value_fmt: str = "${:,.0f}",
    label: str = "Daily P&L",
) -> str | None:
    """Signed bars on a zero axis - one bar per period.

    This is the chart the reports have been missing: ``attribution``
    computes a gap-filled ``daily_series`` on EVERY report and nothing has
    ever drawn it. Gap-filled matters - an axis that silently omits flat
    days overstates how continuously the bot traded.
    """
    if not points:
        return None
    vals = [float(v) for _, v in points]
    vmax = max(abs(v) for v in vals) or 1.0
    pad_x, pad_top, pad_bot = 8, 18, 26
    plot_h = height - pad_top - pad_bot
    zero_y = pad_top + plot_h / 2.0
    n = len(points)
    slot = (width - 2 * pad_x) / n
    bar_w = max(1.0, min(slot * 0.72, 26.0))

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        f'role="img" aria-label="{html.escape(label)} chart">'
    ]
    parts.append(
        f'<line x1="{pad_x}" y1="{zero_y:.1f}" x2="{width - pad_x}" '
        f'y2="{zero_y:.1f}" stroke="{_GRID}" stroke-width="1" opacity="0.5"/>'
    )
    total = 0.0
    for i, (_lbl, v) in enumerate(points):
        total += float(v)
        h = abs(float(v)) / vmax * (plot_h / 2.0)
        x = pad_x + i * slot + (slot - bar_w) / 2.0
        y = zero_y - h if v >= 0 else zero_y
        colour = _POS if v >= 0 else _NEG
        parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" '
            f'height="{max(0.8, h):.1f}" fill="{colour}"/>'
        )
    parts.append(
        f'<text x="{pad_x}" y="12" font-size="11" fill="currentColor">'
        f"{html.escape(label)} - total {html.escape(_fmt(value_fmt, total))}</text>"
    )
    parts.append(
        f'<text x="{pad_x}" y="{height - 8}" font-size="10" fill="{_MUTED}">'
        f"{html.escape(str(points[0][0]))}</text>"
    )
    parts.append(
        f'<text x="{width - pad_x}" y="{height - 8}" font-size="10" '
        f'fill="{_MUTED}" text-anchor="end">'
        f"{html.escape(str(points[-1][0]))}</text>"
    )
    parts.append("</svg>")
    return "".join(parts)


def histogram_svg(
    buckets: Sequence[tuple[str, float]],
    *,
    width: int = 860,
    height: int = 190,
    label: str = "Distribution",
) -> str | None:
    """Vertical count histogram over labelled buckets."""
    if not buckets:
        return None
    vals = [float(v) for _, v in buckets]
    vmax = max(vals) or 1.0
    pad_x, pad_top, pad_bot = 8, 18, 30
    plot_h = height - pad_top - pad_bot
    n = len(buckets)
    slot = (width - 2 * pad_x) / n
    bar_w = min(slot * 0.7, 64.0)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        f'role="img" aria-label="{html.escape(label)} histogram">'
    ]
    base_y = pad_top + plot_h
    parts.append(
        f'<line x1="{pad_x}" y1="{base_y:.1f}" x2="{width - pad_x}" '
        f'y2="{base_y:.1f}" stroke="{_GRID}" stroke-width="1" opacity="0.5"/>'
    )
    for i, (lbl, v) in enumerate(buckets):
        fv = float(v)
        h = (fv / vmax) * plot_h
        x = pad_x + i * slot + (slot - bar_w) / 2.0
        parts.append(
            f'<rect x="{x:.1f}" y="{base_y - h:.1f}" width="{bar_w:.1f}" '
            f'height="{max(0.8, h):.1f}" fill="{_EDGE}" fill-opacity="0.55" '
            f'stroke="{_EDGE}" stroke-width="1"/>'
        )
        count_txt = str(int(fv)) if fv.is_integer() else f"{fv:g}"
        parts.append(
            f'<text x="{x + bar_w / 2:.1f}" y="{base_y - h - 4:.1f}" '
            f'font-size="10" fill="currentColor" text-anchor="middle">'
            f"{html.escape(count_txt)}</text>"
        )
        parts.append(
            f'<text x="{x + bar_w / 2:.1f}" y="{base_y + 13:.1f}" '
            f'font-size="10" fill="{_MUTED}" text-anchor="middle">'
            f"{html.escape(str(lbl))}</text>"
        )
    parts.append(
        f'<text x="{pad_x}" y="12" font-size="11" fill="currentColor">'
        f"{html.escape(label)}</text>"
    )
    parts.append("</svg>")
    return "".join(parts)


def underwater_svg(
    points: Sequence[tuple[str, float]],
    *,
    width: int = 860,
    height: int = 160,
    label: str = "Drawdown",
) -> str | None:
    """Underwater curve - percent below the running peak, always <= 0.

    Takes the same (label, equity) points as the equity chart and derives
    the drawdown itself, so the two charts can never disagree.
    """
    if len(points) < 2:
        return None
    vals = [float(v) for _, v in points]
    peak = vals[0]
    dd: list[float] = []
    for v in vals:
        peak = max(peak, v)
        dd.append(0.0 if peak <= 0 else (v - peak) / peak * 100.0)
    worst = min(dd)
    span = abs(worst) or 1.0

    pad_x, pad_top, pad_bot = 8, 18, 20
    plot_h = height - pad_top - pad_bot
    n = len(dd)
    step = (width - 2 * pad_x) / max(1, n - 1)

    def x_at(i: int) -> float:
        return pad_x + i * step

    def y_at(d: float) -> float:
        return pad_top + (abs(d) / span) * plot_h

    pts = " ".join(f"{x_at(i):.1f},{y_at(d):.1f}" for i, d in enumerate(dd))
    poly = f"{pad_x:.1f},{pad_top:.1f} {pts} {x_at(n - 1):.1f},{pad_top:.1f}"
    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        f'role="img" aria-label="{html.escape(label)} chart">',
        f'<polygon points="{poly}" fill="{_NEG}" fill-opacity="{_FILL_OPACITY}"/>',
        f'<polyline points="{pts}" fill="none" stroke="{_NEG}" '
        f'stroke-width="1.6" stroke-linejoin="round"/>',
        f'<line x1="{pad_x}" y1="{pad_top}" x2="{width - pad_x}" '
        f'y2="{pad_top}" stroke="{_GRID}" stroke-width="1" opacity="0.5"/>',
        f'<text x="{pad_x}" y="12" font-size="11" fill="currentColor">'
        f"{html.escape(label)} - worst {worst:.2f}%</text>",
        "</svg>",
    ]
    return "".join(parts)


def dual_line_svg(
    series_a: Sequence[tuple[str, float]],
    series_b: Sequence[tuple[str, float]],
    *,
    width: int = 860,
    height: int = 220,
    label_a: str = "Account",
    label_b: str = "SPY",
) -> str | None:
    """Two normalised lines on one axis (both rebased to 100 at the start).

    Used for the equity-vs-SPY overlay. ``spy_close`` has always been in
    the same snapshot rows as the equity the chart already draws; it was
    simply never plotted.
    """
    if len(series_a) < 2 or len(series_b) < 2:
        return None
    a0 = float(series_a[0][1]) or 1.0
    b0 = float(series_b[0][1]) or 1.0
    a = [float(v) / a0 * 100.0 for _, v in series_a]
    b = [float(v) / b0 * 100.0 for _, v in series_b]
    lo = min(min(a), min(b))
    hi = max(max(a), max(b))
    span = (hi - lo) or 1.0
    pad_x, pad_top, pad_bot = 8, 18, 22
    plot_h = height - pad_top - pad_bot

    def line(vals: list[float], colour: str, dash: str = "") -> str:
        step = (width - 2 * pad_x) / max(1, len(vals) - 1)
        pts = " ".join(
            f"{pad_x + i * step:.1f},{pad_top + (hi - v) / span * plot_h:.1f}"
            for i, v in enumerate(vals)
        )
        d = f' stroke-dasharray="{dash}"' if dash else ""
        return (
            f'<polyline points="{pts}" fill="none" stroke="{colour}" '
            f'stroke-width="1.8" stroke-linejoin="round"{d}/>'
        )

    a_col = _POS if a[-1] >= a[0] else _NEG
    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        f'role="img" aria-label="{html.escape(label_a)} versus '
        f'{html.escape(label_b)} chart">',
        line(a, a_col),
        line(b, _MUTED, dash="4 3"),
        f'<text x="{pad_x}" y="12" font-size="11" fill="currentColor">'
        f"{html.escape(label_a)} {a[-1] - 100:+.1f}% vs "
        f"{html.escape(label_b)} {b[-1] - 100:+.1f}% (rebased to 100)</text>",
        "</svg>",
    ]
    return "".join(parts)


def waterfall_svg(
    steps: Sequence[tuple[str, float]],
    *,
    width: int = 860,
    height: int = 200,
    value_fmt: str = "${:,.2f}",
    label: str = "Gross to net",
) -> str | None:
    """Cumulative waterfall: gross edge, minus costs, to net.

    The final step is drawn as a total bar from zero rather than a
    floating delta.
    """
    if not steps:
        return None
    running = 0.0
    tops: list[tuple[float, float, float]] = []
    for _lbl, v in steps:
        start = running
        running += float(v)
        tops.append((start, running, float(v)))
    lo = min([0.0] + [min(s, e) for s, e, _ in tops])
    hi = max([0.0] + [max(s, e) for s, e, _ in tops])
    span = (hi - lo) or 1.0

    pad_x, pad_top, pad_bot = 8, 18, 30
    plot_h = height - pad_top - pad_bot
    n = len(steps) + 1
    slot = (width - 2 * pad_x) / n
    bar_w = min(slot * 0.62, 70.0)

    def y_of(v: float) -> float:
        return pad_top + (hi - v) / span * plot_h

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        f'role="img" aria-label="{html.escape(label)} waterfall">',
        f'<line x1="{pad_x}" y1="{y_of(0.0):.1f}" x2="{width - pad_x}" '
        f'y2="{y_of(0.0):.1f}" stroke="{_GRID}" stroke-width="1" opacity="0.5"/>',
    ]
    for i, (step_pair, top_tuple) in enumerate(zip(steps, tops)):
        lbl = step_pair[0]
        start, end, val = top_tuple
        x = pad_x + i * slot + (slot - bar_w) / 2.0
        y0, y1 = y_of(start), y_of(end)
        top, h = min(y0, y1), abs(y1 - y0)
        colour = _POS if val >= 0 else _COST
        parts.append(
            f'<rect x="{x:.1f}" y="{top:.1f}" width="{bar_w:.1f}" '
            f'height="{max(0.8, h):.1f}" fill="{colour}" fill-opacity="0.75" '
            f'stroke="{colour}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x + bar_w / 2:.1f}" y="{top - 4:.1f}" font-size="10" '
            f'fill="currentColor" text-anchor="middle">'
            f"{html.escape(_fmt(value_fmt, val))}</text>"
        )
        parts.append(
            f'<text x="{x + bar_w / 2:.1f}" y="{height - 12:.1f}" font-size="10" '
            f'fill="{_MUTED}" text-anchor="middle">{html.escape(str(lbl))}</text>'
        )
    x = pad_x + len(steps) * slot + (slot - bar_w) / 2.0
    y_top = min(y_of(0.0), y_of(running))
    h = abs(y_of(running) - y_of(0.0))
    tot_col = _POS if running >= 0 else _NEG
    parts.append(
        f'<rect x="{x:.1f}" y="{y_top:.1f}" width="{bar_w:.1f}" '
        f'height="{max(0.8, h):.1f}" fill="{tot_col}" stroke="{tot_col}" '
        f'stroke-width="1"/>'
    )
    parts.append(
        f'<text x="{x + bar_w / 2:.1f}" y="{y_top - 4:.1f}" font-size="10" '
        f'fill="currentColor" text-anchor="middle" font-weight="700">'
        f"{html.escape(_fmt(value_fmt, running))}</text>"
    )
    parts.append(
        f'<text x="{x + bar_w / 2:.1f}" y="{height - 12:.1f}" font-size="10" '
        f'fill="{_MUTED}" text-anchor="middle">Net</text>'
    )
    parts.append(
        f'<text x="{pad_x}" y="12" font-size="11" fill="currentColor">'
        f"{html.escape(label)}</text>"
    )
    parts.append("</svg>")
    return "".join(parts)


def heatmap_svg(
    rows: Sequence[str],
    cols: Sequence[str],
    values: Sequence[Sequence[float | None]],
    *,
    width: int = 860,
    cell_h: int = 26,
    label_w: int = 90,
    value_fmt: str = "${:,.0f}",
    label: str = "Heatmap",
) -> str | None:
    """Signed heatmap. ``None`` cells render empty rather than as zero -
    no-data and break-even are different facts."""
    if not rows or not cols:
        return None
    finite = [
        abs(float(v))
        for row in values
        for v in row
        if v is not None and float(v) == float(v)
    ]
    vmax = (max(finite) if finite else 1.0) or 1.0
    head_h = 18
    height = head_h + cell_h * len(rows) + 8
    cell_w = (width - label_w - 8) / len(cols)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        f'role="img" aria-label="{html.escape(label)}">'
    ]
    for j, c in enumerate(cols):
        parts.append(
            f'<text x="{label_w + j * cell_w + cell_w / 2:.1f}" y="12" '
            f'font-size="10" fill="{_MUTED}" text-anchor="middle">'
            f"{html.escape(str(c))}</text>"
        )
    for i, r in enumerate(rows):
        y = head_h + i * cell_h
        parts.append(
            f'<text x="{label_w - 8}" y="{y + cell_h / 2 + 3:.1f}" font-size="11" '
            f'fill="currentColor" text-anchor="end">{html.escape(str(r))}</text>'
        )
        row = values[i] if i < len(values) else []
        for j in range(len(cols)):
            v = row[j] if j < len(row) else None
            x = label_w + j * cell_w
            if v is None:
                parts.append(
                    f'<rect x="{x:.1f}" y="{y:.1f}" width="{cell_w - 2:.1f}" '
                    f'height="{cell_h - 2}" fill="none" stroke="{_GRID}" '
                    f'stroke-width="0.5" opacity="0.35"/>'
                )
                continue
            fv = float(v)
            colour = _POS if fv >= 0 else _NEG
            op = min(0.85, 0.12 + abs(fv) / vmax * 0.73)
            parts.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{cell_w - 2:.1f}" '
                f'height="{cell_h - 2}" fill="{colour}" fill-opacity="{op:.2f}"/>'
            )
            parts.append(
                f'<text x="{x + cell_w / 2 - 1:.1f}" y="{y + cell_h / 2 + 3:.1f}" '
                f'font-size="9" fill="currentColor" text-anchor="middle">'
                f"{html.escape(_fmt(value_fmt, fv))}</text>"
            )
    parts.append("</svg>")
    return "".join(parts)


def matrix_svg(
    labels: Sequence[str],
    values: Sequence[Sequence[float | None]],
    *,
    width: int = 620,
    cell: int = 40,
    label_w: int = 110,
    label: str = "Correlation",
) -> str | None:
    """Symmetric -1..+1 correlation matrix.

    High POSITIVE correlation is the warning here - sleeves that move
    together are not diversified - so it is drawn in the negative colour
    and anti-correlation in the positive one.
    """
    if not labels:
        return None
    n = len(labels)
    head_h = 16
    height = head_h + cell * n + 8
    total_w = max(width, label_w + cell * n + 8)

    parts = [
        f'<svg viewBox="0 0 {total_w} {height}" width="100%" height="{height}" '
        f'role="img" aria-label="{html.escape(label)} matrix">'
    ]
    for j, c in enumerate(labels):
        parts.append(
            f'<text x="{label_w + j * cell + cell / 2:.1f}" y="11" font-size="9" '
            f'fill="{_MUTED}" text-anchor="middle">'
            f"{html.escape(str(c)[:6])}</text>"
        )
    for i, r in enumerate(labels):
        y = head_h + i * cell
        parts.append(
            f'<text x="{label_w - 8}" y="{y + cell / 2 + 3:.1f}" font-size="10" '
            f'fill="currentColor" text-anchor="end">'
            f"{html.escape(str(r)[:16])}</text>"
        )
        row = values[i] if i < len(values) else []
        for j in range(n):
            v = row[j] if j < len(row) else None
            x = label_w + j * cell
            if v is None:
                parts.append(
                    f'<rect x="{x:.1f}" y="{y:.1f}" width="{cell - 2}" '
                    f'height="{cell - 2}" fill="none" stroke="{_GRID}" '
                    f'stroke-width="0.5" opacity="0.35"/>'
                )
                continue
            fv = max(-1.0, min(1.0, float(v)))
            colour = _NEG if fv >= 0 else _POS
            op = min(0.85, 0.08 + abs(fv) * 0.77)
            parts.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{cell - 2}" '
                f'height="{cell - 2}" fill="{colour}" fill-opacity="{op:.2f}"/>'
            )
            parts.append(
                f'<text x="{x + cell / 2 - 1:.1f}" y="{y + cell / 2 + 3:.1f}" '
                f'font-size="9" fill="currentColor" text-anchor="middle">'
                f"{fv:+.2f}</text>"
            )
    parts.append("</svg>")
    return "".join(parts)


def dated_line_svg(
    points: Sequence[tuple[str, float]],
    *,
    width: int = 860,
    height: int = 170,
    label: str = "Rolling Sharpe",
    zero_line: bool = True,
) -> str | None:
    """A real dated line chart - used for rolling Sharpe, which until now
    could only be drawn as a 240px sparkline with no x-axis at all, even
    though ``rolling_sharpe_dates`` was computed right alongside it."""
    if len(points) < 2:
        return None
    vals = [float(v) for _, v in points]
    lo, hi = min(vals + [0.0]), max(vals + [0.0])
    span = (hi - lo) or 1.0
    pad_x, pad_top, pad_bot = 8, 18, 22
    plot_h = height - pad_top - pad_bot
    step = (width - 2 * pad_x) / max(1, len(vals) - 1)

    def y_of(v: float) -> float:
        return pad_top + (hi - v) / span * plot_h

    pts = " ".join(
        f"{pad_x + i * step:.1f},{y_of(v):.1f}" for i, v in enumerate(vals)
    )
    colour = _POS if vals[-1] >= 0 else _NEG
    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        f'role="img" aria-label="{html.escape(label)} chart">'
    ]
    if zero_line and lo <= 0.0 <= hi:
        parts.append(
            f'<line x1="{pad_x}" y1="{y_of(0.0):.1f}" x2="{width - pad_x}" '
            f'y2="{y_of(0.0):.1f}" stroke="{_GRID}" stroke-width="1" '
            f'stroke-dasharray="4 4" opacity="0.6"/>'
        )
    parts.append(
        f'<polyline points="{pts}" fill="none" stroke="{colour}" '
        f'stroke-width="1.8" stroke-linejoin="round"/>'
    )
    parts.append(
        f'<text x="{pad_x}" y="12" font-size="11" fill="currentColor">'
        f"{html.escape(label)} - last {vals[-1]:.2f}, "
        f"high {hi:.2f}, low {lo:.2f}</text>"
    )
    parts.append(
        f'<text x="{pad_x}" y="{height - 6}" font-size="10" fill="{_MUTED}">'
        f"{html.escape(str(points[0][0]))}</text>"
    )
    parts.append(
        f'<text x="{width - pad_x}" y="{height - 6}" font-size="10" '
        f'fill="{_MUTED}" text-anchor="end">'
        f"{html.escape(str(points[-1][0]))}</text>"
    )
    parts.append("</svg>")
    return "".join(parts)


def grouped_bar_svg(
    groups: Sequence[tuple[str, Sequence[tuple[str, float]]]],
    *,
    width: int = 860,
    height: int = 210,
    label: str = "By group",
) -> str | None:
    """Clustered bars - e.g. projected P&L per strategy across capital
    tiers, which the projections table has always carried as numbers
    only."""
    if not groups:
        return None
    all_vals = [float(v) for _, series in groups for _, v in series]
    if not all_vals:
        return None
    vmax = max(abs(v) for v in all_vals) or 1.0
    pad_x, pad_top, pad_bot = 8, 18, 30
    plot_h = height - pad_top - pad_bot
    zero_y = pad_top + plot_h / 2.0
    gslot = (width - 2 * pad_x) / len(groups)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        f'role="img" aria-label="{html.escape(label)} chart">',
        f'<line x1="{pad_x}" y1="{zero_y:.1f}" x2="{width - pad_x}" '
        f'y2="{zero_y:.1f}" stroke="{_GRID}" stroke-width="1" opacity="0.5"/>',
    ]
    for gi, (gname, series) in enumerate(groups):
        k = max(1, len(series))
        bw = min((gslot * 0.8) / k, 30.0)
        gx = pad_x + gi * gslot + (gslot - bw * k) / 2.0
        for si, (_sname, v) in enumerate(series):
            fv = float(v)
            h = abs(fv) / vmax * (plot_h / 2.0)
            x = gx + si * bw
            y = zero_y - h if fv >= 0 else zero_y
            colour = _POS if fv >= 0 else _NEG
            op = 0.45 + 0.5 * (si + 1) / k
            parts.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(1.0, bw - 2):.1f}" '
                f'height="{max(0.8, h):.1f}" fill="{colour}" '
                f'fill-opacity="{op:.2f}"/>'
            )
        parts.append(
            f'<text x="{gx + bw * k / 2:.1f}" y="{height - 12:.1f}" '
            f'font-size="10" fill="{_MUTED}" text-anchor="middle">'
            f"{html.escape(str(gname)[:14])}</text>"
        )
    first_series = groups[0][1] if groups else []
    legend = ", ".join(html.escape(str(s)) for s, _ in first_series)
    suffix = f" - {legend}" if legend else ""
    parts.append(
        f'<text x="{pad_x}" y="12" font-size="11" fill="currentColor">'
        f"{html.escape(label)}{suffix}</text>"
    )
    parts.append("</svg>")
    return "".join(parts)
