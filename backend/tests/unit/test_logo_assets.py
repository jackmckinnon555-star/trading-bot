"""P.72 — the TRA Trading logo assets stay present, correct, and in sync.

The mark is duplicated across four surfaces on purpose (favicon SVG, PIL
generator, tray, BrandMark.tsx) — these tests pin the committed artifacts so
drift or deletion fails the suite instead of silently shipping a default
Windows icon (the pre-P.72 state).
"""
from __future__ import annotations

from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = BACKEND_DIR.parent

ICO_PATH = BACKEND_DIR / "assets" / "tra.ico"
FAVICON_FRONTEND = REPO_DIR / "frontend" / "public" / "favicon.svg"
FAVICON_BACKEND = BACKEND_DIR / "app" / "web_static" / "favicon.svg"

# Colors from the canonical geometry (gen_logo_assets constants).
GREEN = (46, 204, 113, 255)
BG = (10, 10, 10, 255)


def test_committed_ico_exists_with_all_sizes():
    from PIL import Image

    from scripts.gen_logo_assets import ICO_SIZES

    assert ICO_PATH.exists(), (
        "backend/assets/tra.ico missing — run `python -m scripts.gen_logo_assets`"
    )
    with Image.open(ICO_PATH) as ico:
        found = {tuple(s) for s in ico.info.get("sizes", set())}
    assert {(s, s) for s in ICO_SIZES} <= found, f"ICO sizes present: {sorted(found)}"


def test_favicon_copies_byte_identical_and_letters_free():
    a = FAVICON_FRONTEND.read_bytes()
    b = FAVICON_BACKEND.read_bytes()
    assert a == b, "frontend/public/favicon.svg and backend/app/web_static/favicon.svg drifted"
    text = a.decode("utf-8")
    assert "<text" not in text, "the P.72 mark is letters-free — no <text> element"
    # The three mark colors must be present.
    for color in ("#4ad6ff", "#2ecc71", "#f5a623"):
        assert color in text, f"favicon missing mark color {color}"


def test_draw_mark_pixels_and_determinism():
    from scripts.gen_logo_assets import draw_mark

    img1 = draw_mark(64)
    img2 = draw_mark(64)
    assert img1.size == (64, 64) and img1.mode == "RGBA"
    assert img1.tobytes() == img2.tobytes(), "draw_mark must be deterministic"
    px = img1.load()
    # Center of the green breakout candle body (grid 24.5, 9.5 -> px 49, 19).
    assert px[49, 19] == GREEN, f"expected green candle body, got {px[49, 19]}"
    # A corner pixel is outside the rounded rect -> fully transparent.
    assert px[0, 0][3] == 0, f"corner should be transparent, got {px[0, 0]}"
    # An inside-background pixel (below candle 1's body, x=4 grid -> px 8, y=30 grid -> 60).
    assert px[8, 60][:3] == BG[:3], f"expected dark bg, got {px[8, 60]}"


def test_draw_mark_size_tiers():
    from scripts.gen_logo_assets import AMBER, draw_mark

    # 16px tier: bodies only — NO amber pixels anywhere.
    small = draw_mark(16)
    px = small.load()
    amber_ish = sum(
        1
        for x in range(16)
        for y in range(16)
        if px[x, y][3] > 0
        and abs(px[x, y][0] - AMBER[0]) < 40
        and abs(px[x, y][1] - AMBER[1]) < 40
        and px[x, y][2] < 120
    )
    assert amber_ish == 0, f"16px tier must drop the trend line ({amber_ish} amber px)"
    # 32px tier: trend line present (amber pixels exist).
    mid = draw_mark(32)
    px32 = mid.load()
    amber_mid = sum(
        1
        for x in range(32)
        for y in range(32)
        if px32[x, y][3] > 0
        and abs(px32[x, y][0] - AMBER[0]) < 40
        and abs(px32[x, y][1] - AMBER[1]) < 40
        and px32[x, y][2] < 120
    )
    assert amber_mid > 0, "24-32px tier keeps the trend line"


def test_tray_icon_draws_the_mark():
    # P.41.N regression guard: the tray must return a fully-materialised
    # 64x64 RGBA image with substantial non-background content.
    pytest.importorskip("PIL")
    from app.tray import _load_icon_image

    img = _load_icon_image()
    assert img is not None
    assert img.size == (64, 64) and img.mode == "RGBA"
    px = img.load()
    colored = sum(
        1
        for x in range(64)
        for y in range(64)
        if px[x, y][3] > 0 and sum(px[x, y][:3]) > 120
    )
    assert colored > 100, f"tray mark too sparse ({colored} colored pixels)"


def test_report_html_embeds_brand_mark():
    from app.modules.reports.report_file_writer import _BRAND_MARK_SVG, render_html

    html_out = render_html(
        cadence="WEEKLY",
        period_label="2026-W27",
        payload={"period_start": "2026-06-29", "period_end": "2026-07-05"},
        narrative_md="Test narrative.",
    )
    assert _BRAND_MARK_SVG in html_out
    assert 'aria-label="TRA Trading logo"' in html_out


def test_favicon_png_committed_and_deterministic(tmp_path):
    """P.77.A — the raster favicon the --app window's taskbar icon comes
    from: committed at frontend/public/favicon.png, 256x256, and the
    generator is deterministic (two runs -> byte-identical output)."""
    from PIL import Image

    from scripts.gen_logo_assets import write_favicon_png

    committed = (
        Path(__file__).resolve().parents[2].parent
        / "frontend" / "public" / "favicon.png"
    )
    assert committed.is_file(), "frontend/public/favicon.png must be committed"
    with Image.open(committed) as img:
        assert img.size == (256, 256)

    a = write_favicon_png(tmp_path / "a.png")
    b = write_favicon_png(tmp_path / "b.png")
    assert a.read_bytes() == b.read_bytes()
    with Image.open(a) as img:
        assert img.size == (256, 256)
