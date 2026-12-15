/**
 * Duration vs P&L scatter — tests the "68.9% time-exit" hypothesis live.
 *
 * X = trade duration in minutes; Y = realized P&L in dollars. Each point
 * is colored by exit reason (target hit = green, stop = red, time = amber).
 */
import {
  ResponsiveContainer,
  ScatterChart,
  Scatter,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
  ReferenceLine,
  Cell,
} from "recharts";
import { chartTheme } from "./chartTheme";
import { fmtMoney } from "../../lib/format";

export interface DurationPoint {
  duration_min: number;
  pnl: number;
  reason: string;
}

const reasonColor: Record<string, (t: ReturnType<typeof chartTheme>) => string> = {
  TARGET_HIT: (t) => t.pos,
  TARGET_SCALED: (t) => t.posStrong,
  STOP_ATR: (t) => t.neg,
  STOP_TRAIL: (t) => t.neg,
  TIME_MAX_HOLD: (t) => t.amber,
  TIME_FORCED_EOD: (t) => t.amber,
};

export function DurationScatter({
  data,
  height = 280,
}: {
  data: DurationPoint[];
  height?: number;
}) {
  const t = chartTheme();
  return (
    <ResponsiveContainer width="100%" height={height}>
      <ScatterChart margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
        <CartesianGrid stroke={t.grid} strokeDasharray="3 3" />
        <XAxis
          type="number"
          dataKey="duration_min"
          name="duration"
          unit="m"
          stroke={t.axis}
          tick={{ fill: t.axisLabel, fontSize: 11, fontFamily: t.fontFamily }}
        />
        <YAxis
          type="number"
          dataKey="pnl"
          name="pnl"
          stroke={t.axis}
          tick={{ fill: t.axisLabel, fontSize: 11, fontFamily: t.fontFamily }}
          tickFormatter={(v) => fmtMoney(v)}
        />
        <ReferenceLine y={0} stroke={t.axis} strokeDasharray="4 2" />
        <Tooltip
          contentStyle={{
            background: t.background,
            border: `1px solid ${t.grid}`,
            color: t.axisLabel,
            fontFamily: t.fontFamily,
            fontSize: 12,
          }}
          formatter={(v: number, name: string) =>
            name === "pnl" ? fmtMoney(v) : v
          }
          cursor={{ stroke: t.cyan, strokeWidth: 1 }}
        />
        <Scatter data={data} fill={t.cyan} fillOpacity={0.6}>
          {data.map((p, i) => (
            <Cell
              key={i}
              fill={(reasonColor[p.reason] ?? ((tt) => tt.cyan))(t)}
            />
          ))}
        </Scatter>
      </ScatterChart>
    </ResponsiveContainer>
  );
}
