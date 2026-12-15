"""P.72 — generate the TRA Trading icon assets from the canonical mark.

The mark: three ascending candlesticks (cyan, cyan, breakout GREEN) with an
amber breakout trend line drawn BEHIND the candles, its arrowhead emerging
past the green candle. Geometry lives on a 32-unit grid and must stay in
sync with `frontend/public/favicon.svg`, `backend/app/tray.py`
`_load_icon_image()`, and `frontend/src/components/chrome/BrandMark.tsx`.

Output: `backend/assets/tra.ico` — a true multi-image ICO with each size
rendered NATIVELY (16/24/32/48/64/128/256; Pillow `append_images` writes
every frame, avoiding the blurry downscale-from-one-image default). The ICO
is COMMITTED so builds never depend on running this script.

Size tiers (small sizes must stay legible):
  - 16px:      candle bodies only (3 rounded rectangles)
  - 24-32px:   bodies + wicks + trend line (no arrowhead)
  - >=48px:    full detail (bodies + wicks + line + arrowhead)

Deterministic: pure geometry, no timestamps/randomness — two runs produce
identical bytes (same Pillow version).

    python -m scripts.gen_logo_assets          # writes backend/assets/tra.ico
"""
from __future__ import annotations

from pathlib import Path

# Canonical 32-unit-grid geometry (kept as plain data so the tray + tests
# can reason about it).
GRID = 32.0
BG = (10, 10, 10, 255)          # #0a0a0a
CYAN = (74, 214, 255, 255)      # #4ad6ff
GREEN = (46, 204, 113, 255)     # #2ecc71
AMBER = (245, 166, 35, 255)     # #f5a623
CORNER_RADIUS = 5.0

# (body_x0, body_y0, body_x1, body_y1, wick_x0, wick_y0, wick_x1, wick_y1, color)
CANDLES = (
    (5.0, 18.0, 10.0, 25.0, 6.75, 16.0, 8.25, 27.0, CYAN),
    (13.5, 12.0, 18.5, 20.0, 15.25, 10.0, 16.75, 22.0, CYAN),
    (22.0, 5.0, 27.0, 14.0, 23.75, 3.0, 25.25, 16.0, GREEN),
)
TREND_LINE = ((4.0, 26.0), (13.0, 19.0), (19.0, 21.0), (28.0, 6.0))
ARROWHEAD = ((28.0, 6.0), (27.5, 10.6), (24.2, 8.6))
LINE_WIDTH = 2.0

ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
_SUPERSAMPLE = 4  # render at 4x then LANCZOS-downscale for antialiasing


def draw_mark(size: int) -> "object":
    """Render the TRA mark at `size`x`size` as an RGBA PIL Image.

    Applies the size tiers documented in the module docstring. Fully
    materialises the image (`img.load()`) per the P.41.N discipline so
    downstream consumers (pystray, ICO save) never lazily re-read a stream.
    """
    from PIL import Image, ImageDraw

    ss = size * _SUPERSAMPLE
    k = ss / GRID  # grid-unit -> supersampled-pixel scale
    img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Background rounded square (transparent corners).
    draw.rounded_rectangle(
        [0, 0, ss - 1, ss - 1], radius=CORNER_RADIUS * k, fill=BG
    )

    # Amber trend line + arrowhead — BEHIND the candles (>=24px tiers).
    if size >= 24:
        pts = [(x * k, y * k) for x, y in TREND_LINE]
        draw.line(pts, fill=AMBER, width=max(1, round(LINE_WIDTH * k)), joint="curve")
        # Round caps: dot the endpoints (ImageDraw.line caps are square).
        r = (LINE_WIDTH * k) / 2.0
        for x, y in (pts[0], pts[-1]):
            draw.ellipse([x - r, y - r, x + r, y + r], fill=AMBER)
        if size >= 48:
            draw.polygon([(x * k, y * k) for x, y in ARROWHEAD], fill=AMBER)

    # Wicks (>=24px), then bodies (always) — bodies paint over the line.
    for bx0, by0, bx1, by1, wx0, wy0, wx1, wy1, color in CANDLES:
        if size >= 24:
            draw.rounded_rectangle(
                [wx0 * k, wy0 * k, wx1 * k, wy1 * k],
                radius=((wx1 - wx0) / 2.0) * k,
                fill=color,
            )
        draw.rounded_rectangle(
            [bx0 * k, by0 * k, bx1 * k, by1 * k], radius=1.0 * k, fill=color
        )

    img = img.resize((size, size), Image.LANCZOS)
    img.load()
    return img


def write_ico(out_path: Path) -> Path:
    """Write the committed multi-resolution ICO (every size a native frame)."""
    frames = [draw_mark(s) for s in ICO_SIZES]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Pillow uses the FIRST image + append_images as explicit ICO frames when
    # `sizes` matches; passing largest-first keeps viewers happy.
    ordered = sorted(zip(ICO_SIZES, frames), key=lambda t: -t[0])
    biggest = ordered[0][1]
    biggest.save(
        out_path,
        format="ICO",
        append_images=[img for _, img in ordered[1:]],
        sizes=[(s, s) for s, _ in ordered],
    )
    return out_path


def verify_ico(path: Path) -> None:
    """Self-check: the written ICO must contain every expected size."""
    from PIL import Image

    with Image.open(path) as ico:
        found = {tuple(s) for s in getattr(ico, "info", {}).get("sizes", set())}
    expected = {(s, s) for s in ICO_SIZES}
    missing = expected - found
    if missing:
        raise SystemExit(f"ICO at {path} missing sizes: {sorted(missing)}")


def write_favicon_png(out_path: Path, *, size: int = 256) -> Path:
    """P.77.A — a raster favicon for the standalone `--app` window.

    Chromium app-mode windows take their TASKBAR icon from the page
    favicon; the SVG favicon alone renders a generic globe there, so we
    ship a 256×256 PNG of the same mark (deterministic — regenerating
    yields byte-identical output, pinned by a unit test)."""
    img = draw_mark(size)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def main() -> int:
    backend_dir = Path(__file__).resolve().parents[1]
    ico = write_ico(backend_dir / "assets" / "tra.ico")
    verify_ico(ico)
    print(f"Wrote {ico} ({ico.stat().st_size} bytes, sizes={list(ICO_SIZES)})")
    png = write_favicon_png(
        backend_dir.parent / "frontend" / "public" / "favicon.png"
    )
    print(f"Wrote {png} ({png.stat().st_size} bytes, 256x256)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
