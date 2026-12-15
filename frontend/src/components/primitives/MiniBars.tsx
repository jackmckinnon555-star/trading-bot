/**
 * MiniBars (P.98 H) — a tiny diverging bar chart around a zero line.
 *
 * One bar per item: up from zero in `var(--pos)`, down in `var(--neg)`. An
 * item with no value (a day with nothing to count) is drawn as a flat neutral
 * tick, so it is shown rather than skipped. Each item's hover title sits on a
 * transparent, full-height area covering its whole slot, so a 1px tick is as
 * easy to hover as a tall bar. The chart is one image to assistive
 * technology, so `ariaLabel` should summarise the values. Pure SVG, like
 * Sparkline.
 *
 * P.99 — a `muted` item (a day before the P/L baseline) is drawn grey and
 * faint and does not set the scale, so a large loss before a reset can't
 * flatten every bar after it. When nothing unmuted has a value, the muted
 * values set the scale instead.
 */
import { useMemo } from "react";

export interface MiniBarDatum {
  key: string;
  value: number | null;
  title: string;
  /** Drawn at full strength (e.g. today's still-moving bar). */
  highlight?: boolean;
  /** Drawn grey and faint, and left out of the scale. */
  muted?: boolean;
}

export interface MiniBarsProps {
  data: MiniBarDatum[];
  width?: number;
  height?: number;
  gap?: number;
  ariaLabel?: string;
  className?: string;
}

interface Bar {
  key: string;
  x: number;
  y: number;
  w: number;
  h: number;
  fill: string;
  title: string;
  opacity: number;
  muted: boolean;
  slotX: number;
  slotW: number;
}

const r2 = (v: number) => Math.round(v * 100) / 100;

export function MiniBars({
  data,
  width = 84,
  height = 18,
  gap = 1,
  ariaLabel,
  className,
}: MiniBarsProps) {
  const bars = useMemo<Bar[]>(() => {
    const n = data.length;
    if (n === 0) return [];
    const values = data.map((d) =>
      typeof d.value === "number" && Number.isFinite(d.value) ? d.value : null,
    );
    const scaleOf = (includeMuted: boolean) =>
      values.reduce<number>(
        (m, v, i) =>
          v === null || (!includeMuted && data[i]?.muted === true)
            ? m
            : Math.max(m, Math.abs(v)),
        0,
      );
    let maxAbs = scaleOf(false);
    if (maxAbs === 0) maxAbs = scaleOf(true);
    const slot = width / n;
    const w = Math.max(1, slot - gap);
    const mid = height / 2;
    const full = mid - 0.5;
    return data.map((d, i) => {
      const v = values[i] ?? null;
      const muted = d.muted === true;
      const x = i * slot + (slot - w) / 2;
      const common = {
        key: d.key,
        x: r2(x),
        w: r2(w),
        title: d.title,
        opacity: muted ? 0.5 : d.highlight === true ? 1 : 0.8,
        muted,
        slotX: r2(i * slot),
        slotW: r2(slot),
      };
      if (v === null || v === 0 || maxAbs === 0) {
        return { ...common, y: r2(mid - 0.5), h: 1, fill: "var(--text-tertiary)" };
      }
      // A muted value beyond the scale is capped at full height.
      const h = Math.min(full, Math.max(1, (Math.abs(v) / maxAbs) * full));
      return {
        ...common,
        y: r2(v > 0 ? mid - h : mid),
        h: r2(h),
        fill: muted ? "var(--text-tertiary)" : v > 0 ? "var(--pos)" : "var(--neg)",
      };
    });
  }, [data, width, height, gap]);

  return (
    <svg
      className={className}
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={ariaLabel ?? "daily bars"}
      style={{ display: "block" }}
    >
      {bars.map((b) => (
        <g key={b.key}>
          <rect
            data-bar=""
            data-muted={b.muted ? "" : undefined}
            x={b.x}
            y={b.y}
            width={b.w}
            height={b.h}
            fill={b.fill}
            opacity={b.opacity}
          />
          <rect
            data-hit=""
            x={b.slotX}
            y={0}
            width={b.slotW}
            height={height}
            fill="#000"
            fillOpacity={0}
            pointerEvents="all"
          >
            <title>{b.title}</title>
          </rect>
        </g>
      ))}
    </svg>
  );
}
