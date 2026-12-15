/**
 * RegimeBars — vertical bars of cumulative P&L per regime.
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
import { regimeColor } from "../../lib/colors";

export interface RegimeRow {
  regime: string;
  pnl: number;
  trades: number;
  win_rate: number;
}

export function RegimeBars({
  rows,
  height = 240,
}: {
  rows: RegimeRow[];
  height?: number;
}) {
  const t = chartTheme();
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={rows} margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
        <CartesianGrid stroke={t.grid} strokeDasharray="3 3" />
        <XAxis
          dataKey="regime"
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
            <Cell
              key={i}
              fill={r.pnl >= 0 ? t.pos : t.neg}
              stroke={regimeColor(r.regime)}
              strokeWidth={1}
            />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
