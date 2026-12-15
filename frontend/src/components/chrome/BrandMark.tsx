/**
 * BrandMark — the TRA Trading logo mark (P.72).
 *
 * Three ascending candlesticks (cyan, cyan, breakout green) with an amber
 * trend line drawn BEHIND the candles, its arrowhead emerging past the
 * green candle. Inline SVG on the canonical 32-unit grid — keep the
 * geometry in sync with `frontend/public/favicon.svg`,
 * `backend/scripts/gen_logo_assets.py`, and `backend/app/tray.py`.
 */
export function BrandMark({ size = 20 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      role="img"
      aria-label="TRA Trading logo"
      style={{ flexShrink: 0, display: "block" }}
    >
      <rect width="32" height="32" rx="5" fill="#0a0a0a" />
      <path
        d="M4 26 L13 19 L19 21 L28 6"
        stroke="#f5a623"
        strokeWidth="2"
        fill="none"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path d="M28 6 L27.5 10.6 L24.2 8.6 Z" fill="#f5a623" />
      <rect x="6.75" y="16" width="1.5" height="11" rx="0.75" fill="#4ad6ff" />
      <rect x="15.25" y="10" width="1.5" height="12" rx="0.75" fill="#4ad6ff" />
      <rect x="23.75" y="3" width="1.5" height="13" rx="0.75" fill="#2ecc71" />
      <rect x="5" y="18" width="5" height="7" rx="1" fill="#4ad6ff" />
      <rect x="13.5" y="12" width="5" height="8" rx="1" fill="#4ad6ff" />
      <rect x="22" y="5" width="5" height="9" rx="1" fill="#2ecc71" />
    </svg>
  );
}
