/**
 * Equity curve + drawdown overlay (Recharts).
 *
 * Two series on stacked Y-axes:
 *   - line: combined cumulative P&L (green when positive, red when negative)
 *   - area: drawdown as a negative band below zero (red, alpha 0.25)
 *
 * Step 43 swaps this for Lightweight Charts (~45KB gz vs ~120KB for the
 * Recharts subset we'd need). For the MVP Recharts is fine.
 */
import {
  ResponsiveContainer,
  ComposedChart,
  Line,
  Area,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
  ReferenceLine,
} from "recharts";
import { chartTheme } from "./chartTheme";
import { fmtMoney } from "../../lib/format";

export interface EquityPoint {
  ts: string;
  equity: number;
  drawdown: number;
}

export interface EquityCurveProps {
  data: EquityPoint[];
  height?: number;
}

export function EquityCurve({ data, height = 280 }: EquityCurveProps) {
  const t = chartTheme();
  return (
    <ResponsiveContainer width="100%" height={height}>
      <ComposedChart
        data={data}
        margin={{ top: 8, right: 16, bottom: 8, left: 0 }}
      >
        <defs>
          <linearGradient id="eq-pos" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={t.pos} stopOpacity={0.35} />
            <stop offset="100%" stopColor={t.pos} stopOpacity={0.0} />
          </linearGradient>
          <linearGradient id="eq-dd" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={t.neg} stopOpacity={0.0} />
            <stop offset="100%" stopColor={t.neg} stopOpacity={0.35} />
          </linearGradient>
        </defs>
        <CartesianGrid stroke={t.grid} strokeDasharray="3 3" />
        <XAxis
          dataKey="ts"
          stroke={t.axis}
          tick={{ fill: t.axisLabel, fontSize: 11, fontFamily: t.fontFamily }}
          tickFormatter={(v: string) => v?.slice(11, 16) ?? v}
        />
        <YAxis
          yAxisId="eq"
          orientation="right"
          stroke={t.axis}
          tick={{ fill: t.axisLabel, fontSize: 11, fontFamily: t.fontFamily }}
          tickFormatter={(v) => fmtMoney(v)}
        />
        <YAxis
          yAxisId="dd"
          orientation="left"
          stroke={t.axis}
          tick={{ fill: t.axisLabel, fontSize: 11, fontFamily: t.fontFamily }}
          tickFormatter={(v) => fmtMoney(v)}
        />
        <Tooltip
          contentStyle={{
            background: t.background,
            border: `1px solid ${t.grid}`,
            color: t.axisLabel,
            fontFamily: t.fontFamily,
            fontSize: 12,
          }}
          formatter={(v: number) => fmtMoney(v)}
        />
        <ReferenceLine yAxisId="eq" y={0} stroke={t.axis} strokeDasharray="4 2" />
        <Area
          yAxisId="eq"
          type="monotone"
          dataKey="equity"
          stroke={t.pos}
          fill="url(#eq-pos)"
          strokeWidth={1.5}
          name="Equity"
          dot={false}
          isAnimationActive={false}
        />
        <Area
          yAxisId="dd"
          type="monotone"
          dataKey="drawdown"
          stroke={t.neg}
          fill="url(#eq-dd)"
          strokeWidth={1.0}
          name="Drawdown"
          dot={false}
          isAnimationActive={false}
        />
        <Line
          yAxisId="eq"
          type="monotone"
          dataKey="equity"
          stroke={t.pos}
          strokeWidth={1.75}
          dot={false}
          isAnimationActive={false}
        />
      </ComposedChart>
    </ResponsiveContainer>
  );
}
