/**
 * Signal-tag performance — horizontal bar chart of win-rate × P&L per tag.
 *
 * The LinkedIn screenshot has 13 named tags down the Y-axis. Each row is a
 * horizontal bar colored by sign of net P&L; right-edge label shows count.
 */
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
  Cell,
} from "recharts";
import { chartTheme } from "./chartTheme";
import { fmtMoney } from "../../lib/format";

export interface TagPerformance {
  tag: string;
  pnl: number;
  trades: number;
  win_rate: number;
}

export interface SignalPerformanceProps {
  rows: TagPerformance[];
  height?: number;
}

export function SignalPerformance({
  rows,
  height = 320,
}: SignalPerformanceProps) {
  const t = chartTheme();
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart
        data={rows}
        layout="vertical"
        margin={{ top: 8, right: 32, bottom: 8, left: 64 }}
      >
        <CartesianGrid stroke={t.grid} horizontal={false} strokeDasharray="3 3" />
        <XAxis
          type="number"
          stroke={t.axis}
          tick={{ fill: t.axisLabel, fontSize: 11, fontFamily: t.fontFamily }}
          tickFormatter={(v) => fmtMoney(v)}
        />
        <YAxis
          dataKey="tag"
          type="category"
          stroke={t.axis}
          tick={{ fill: t.axisLabel, fontSize: 11, fontFamily: t.fontFamily }}
          width={140}
        />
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
        />
        <Bar dataKey="pnl" name="pnl" radius={[0, 1, 1, 0]}>
          {rows.map((r, i) => (
            <Cell key={i} fill={r.pnl >= 0 ? t.pos : t.neg} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
