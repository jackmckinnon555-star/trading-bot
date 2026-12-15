/**
 * P&L distribution — overlapping wins (green) + losses (red) histograms.
 *
 * Per LinkedIn screenshot: alpha 0.65 on each fill.
 */
import { useMemo } from "react";
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
} from "recharts";
import { chartTheme } from "./chartTheme";

export interface PnlDistributionProps {
  pnls: number[];
  bins?: number;
  height?: number;
}

interface Bucket {
  bin: number;
  label: string;
  wins: number;
  losses: number;
}

// Exported for unit testing (P.79 F11 — the max value must not be dropped).
export function buildBuckets(pnls: number[], bins: number): Bucket[] {
  if (!pnls.length) return [];
  const min = Math.min(...pnls);
  const max = Math.max(...pnls);
  const span = max - min || 1;
  const step = span / bins;
  const out: Bucket[] = [];
  for (let i = 0; i < bins; i++) {
    const lo = min + i * step;
    const hi = lo + step;
    let wins = 0;
    let losses = 0;
    // P.79 F11 — the LAST bin is inclusive of its upper edge. With `p < hi`
    // on every bin, the single largest trade (p === max === the last bin's
    // hi) fell into no bucket and was silently dropped from the histogram.
    const isLast = i === bins - 1;
    for (const p of pnls) {
      if (p >= lo && (isLast ? p <= hi : p < hi)) {
        if (p >= 0) wins += 1;
        else losses += 1;
      }
    }
    out.push({
      bin: lo,
      label: `${lo.toFixed(0)}`,
      wins,
      losses,
    });
  }
  return out;
}

export function PnlDistribution({
  pnls,
  bins = 24,
  height = 280,
}: PnlDistributionProps) {
  const t = chartTheme();
  const data = useMemo(() => buildBuckets(pnls, bins), [pnls, bins]);
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={data} margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
        <CartesianGrid stroke={t.grid} strokeDasharray="3 3" />
        <XAxis
          dataKey="label"
          stroke={t.axis}
          tick={{ fill: t.axisLabel, fontSize: 11, fontFamily: t.fontFamily }}
        />
        <YAxis
          stroke={t.axis}
          tick={{ fill: t.axisLabel, fontSize: 11, fontFamily: t.fontFamily }}
        />
        <Tooltip
          contentStyle={{
            background: t.background,
            border: `1px solid ${t.grid}`,
            color: t.axisLabel,
            fontFamily: t.fontFamily,
            fontSize: 12,
          }}
        />
        <Bar dataKey="losses" fill={t.neg} fillOpacity={0.65} stackId="d" />
        <Bar dataKey="wins" fill={t.pos} fillOpacity={0.65} stackId="d" />
      </BarChart>
    </ResponsiveContainer>
  );
}
