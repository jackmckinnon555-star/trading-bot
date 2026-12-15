/**
 * HeatCell — single tile of the SectorHeatGrid. Background color interpolates
 * from red (-3%) through black (0%) to green (+3%); text is high-contrast
 * white. Click forwards an onClick callback (Step 25 wires this).
 */
import type { ReactNode } from "react";
import { fmtPct } from "../../lib/format";

export interface HeatCellProps {
  symbol: string;
  pct: number | null | undefined;
  /** Optional secondary metric, rendered small below the percent. */
  sub?: ReactNode;
  /** Cap for the gradient — defaults to 3 (i.e. ±3%). */
  scale?: number;
  onClick?: (symbol: string) => void;
  className?: string;
}

/**
 * Linear interpolation between three stops:
 *   -scale → #b21e1e (red)
 *        0 → #0e0f12 (panel base)
 *   +scale → #1ea556 (green)
 */
function heatColor(pct: number | null | undefined, scale: number): string {
  if (typeof pct !== "number" || !Number.isFinite(pct)) return "var(--bg-panel)";
  const t = Math.max(-1, Math.min(1, pct / scale));
  if (t === 0) return "var(--bg-panel)";
  if (t > 0) {
    // black → green
    const r = Math.round(14 + (30 - 14) * t);
    const g = Math.round(15 + (165 - 15) * t);
    const b = Math.round(18 + (86 - 18) * t);
    return `rgb(${r}, ${g}, ${b})`;
  }
  // black → red
  const m = -t;
  const r = Math.round(14 + (178 - 14) * m);
  const g = Math.round(15 + (30 - 15) * m);
  const b = Math.round(18 + (30 - 18) * m);
  return `rgb(${r}, ${g}, ${b})`;
}

export function HeatCell({
  symbol,
  pct,
  sub,
  scale = 3,
  onClick,
  className,
}: HeatCellProps) {
  const bg = heatColor(pct, scale);
  const interactive = !!onClick;

  return (
    <button
      type="button"
      className={["heat-cell", className].filter(Boolean).join(" ")}
      onClick={() => onClick?.(symbol)}
      tabIndex={interactive ? 0 : -1}
      aria-label={`${symbol} ${fmtPct(pct ?? null)}`}
      style={{
        display: "flex",
        flexDirection: "column",
        justifyContent: "space-between",
        padding: "var(--sp-2) var(--sp-3)",
        background: bg,
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-md)",
        textAlign: "left",
        color: "var(--text-primary)",
        cursor: interactive ? "pointer" : "default",
        minHeight: 64,
        transition: "transform var(--t-fast) var(--ease)",
      }}
      onMouseDown={(e) => {
        if (interactive) e.currentTarget.style.transform = "scale(0.98)";
      }}
      onMouseUp={(e) => (e.currentTarget.style.transform = "")}
      onMouseLeave={(e) => (e.currentTarget.style.transform = "")}
    >
      <span
        style={{
          fontSize: "var(--fs-sm)",
          fontWeight: 700,
          letterSpacing: "0.06em",
        }}
      >
        {symbol}
      </span>
      <span
        className="num"
        style={{ fontSize: "var(--fs-lg)", fontWeight: 700 }}
      >
        {fmtPct(pct ?? null)}
      </span>
      {sub && (
        <span
          style={{
            fontSize: "var(--fs-xs)",
            color: "var(--text-secondary)",
          }}
        >
          {sub}
        </span>
      )}
    </button>
  );
}
