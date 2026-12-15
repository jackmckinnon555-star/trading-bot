"""P.83 — inline-SVG chart builders.

The critical pin: report HTML is SELF-CONTAINED (the writer test asserts
`src=`, `<link`, and `http://` absent), so every SVG must omit the xmlns
declaration (whose value contains http://) and escape all labels.
"""
from __future__ import annotations

import pytest

from app.modules.reports.report_charts import (
    equity_curve_svg,
    hbar_svg,
    sparkline_svg,
)

_FORBIDDEN = ("http://", "https://", "src=", "<link", "xmlns")


@pytest.mark.parametrize("maker", [
    lambda: equity_curve_svg([("07-01", 100.0), ("07-02", 105.0),
                              ("07-03", 95.0)]),
    lambda: hbar_svg([("SMALL_CAP_RUNNER", 110.8), ("IBS_REVERSION", -42.0)]),
    lambda: sparkline_svg([0.1, 0.3, -0.2, 0.4]),
])
def test_svg_is_self_contained(maker):
    svg = maker()
    assert svg is not None and svg.startswith("<svg")
    for bad in _FORBIDDEN:
        assert bad not in svg, f"self-containment broken: {bad!r}"


def test_labels_are_escaped():
    svg = hbar_svg([("<script>alert(1)</script>", 5.0)])
    assert "<script>" not in svg
    assert "&lt;script&gt;" in svg


def test_insufficient_points_return_none():
    assert equity_curve_svg([]) is None
    assert equity_curve_svg([("d", 1.0)]) is None
    assert hbar_svg([]) is None
    assert sparkline_svg([1.0]) is None


def test_hbar_colors_by_sign():
    svg = hbar_svg([("WIN", 10.0), ("LOSS", -10.0)])
    assert "#0a8f3c" in svg  # positive green
    assert "#d13438" in svg  # negative red


def test_equity_curve_flat_series_no_zero_division():
    svg = equity_curve_svg([("a", 100.0), ("b", 100.0), ("c", 100.0)])
    assert svg is not None and "NaN" not in svg
