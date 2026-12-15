/**
 * HourlyBars — average P&L per RTH hour bucket (09:30-16:00 ET).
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

export interface HourlyRow {
  hour: string;       // e.g. "09:30", "10:00", ...
  pnl: number;
  trades: number;
}

export function HourlyBars({
  rows,
  height = 240,
}: {
  rows: HourlyRow[];
  height?: number;
}) {
  const t = chartTheme();
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={rows} margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
        <CartesianGrid stroke={t.grid} strokeDasharray="3 3" />
        <XAxis
          dataKey="hour"
          stroke={t.axis}
          tick={{ fill: t.axisLabel, fontSize: 11, fontFamily: t.fontFamily }}
        />
        <YAxis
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
        <Bar dataKey="pnl">
          {rows.map((r, i) => (
            <Cell key={i} fill={r.pnl >= 0 ? t.pos : t.neg} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
