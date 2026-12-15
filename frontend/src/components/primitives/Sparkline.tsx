/**
 * Sparkline — inline SVG line chart. Used inside StatBlocks (e.g. equity
 * trailing-50-bar mini view) and in the scanner feed.
 *
 * Pure SVG — no chart lib dependency. Auto-scales to width via 100% viewBox.
 */
import { useMemo } from "react";

export interface SparklineProps {
  data: number[];
  width?: number;
  height?: number;
  /** When true, fills the area under the line for emphasis. */
  area?: boolean;
  /** "auto" colors green if last >= first, red otherwise. */
  tone?: "auto" | "pos" | "neg" | "neutral";
  strokeWidth?: number;
  className?: string;
  ariaLabel?: string;
}

export function Sparkline({
  data,
  width = 80,
  height = 20,
  area = false,
  tone = "auto",
  strokeWidth = 1.25,
  className,
  ariaLabel,
}: SparklineProps) {
  const { d, dArea, color } = useMemo(() => {
    if (data.length < 2) {
      return { d: "", dArea: "", color: "var(--text-tertiary)" };
    }
    const finite = data.filter((v) => Number.isFinite(v));
    if (finite.length < 2) {
      return { d: "", dArea: "", color: "var(--text-tertiary)" };
    }
    const min = Math.min(...finite);
    const max = Math.max(...finite);
    const range = max - min || 1;
    const stepX = width / (data.length - 1);

    const pts = data.map((v, i) => {
      const x = i * stepX;
      const y = height - ((v - min) / range) * height;
      return [x, y] as const;
    });

    const path = pts
      .map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(2)} ${y.toFixed(2)}`)
      .join(" ");

    const areaPath = `${path} L${width.toFixed(2)} ${height.toFixed(
      2,
    )} L0 ${height.toFixed(2)} Z`;

    let resolved: string;
    const first = data[0];
    const last = data[data.length - 1];
    if (
      tone === "auto" &&
      typeof first === "number" &&
      typeof last === "number"
    ) {
      resolved = last >= first ? "var(--pos)" : "var(--neg)";
    } else {
      resolved =
        tone === "pos"
          ? "var(--pos)"
          : tone === "neg"
          ? "var(--neg)"
          : "var(--text-secondary)";
    }
    return { d: path, dArea: areaPath, color: resolved };
  }, [data, width, height, tone]);

  return (
    <svg
      className={className}
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={ariaLabel ?? "trend sparkline"}
      style={{ display: "block" }}
    >
      {area && (
        <path
          d={dArea}
          fill={color}
          fillOpacity={0.15}
          stroke="none"
        />
      )}
      <path d={d} fill="none" stroke={color} strokeWidth={strokeWidth} />
    </svg>
  );
}
