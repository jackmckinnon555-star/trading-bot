/**
 * SymbolChart — small inline price chart for one symbol with the bot's
 * BUY/SELL markers overlaid.
 *
 * Wraps `TradeChart` + the `useSymbolBars` and `useTrades` hooks. Used
 * in two places:
 *   1. `SymbolChartGrid` (dashboard row) — one tile per active symbol
 *   2. `TradeChartModal` (operator clicks a trade) — full-size view
 *
 * The bars come from MarketData ring buffer; the markers come from
 * /api/trades filtered to this symbol.
 */
import { useMemo } from "react";
import { Panel, Pill } from "../primitives";
import {
  TradeChart,
  entryMarkerKind,
  type TradeChartMarker,
  type TradeChartPoint,
} from "../charts/TradeChart";
import { useSymbolBars } from "../../lib/hooks/useSymbolBars";
import { useTrades } from "../../lib/hooks/useTrades";
import { fmtPrice, signClass } from "../../lib/format";

export interface SymbolChartProps {
  symbol: string;
  height?: number;
  compact?: boolean;
  lookbackMinutes?: number;
}

export function SymbolChart({
  symbol,
  height = 160,
  compact = true,
  lookbackMinutes = 240,
}: SymbolChartProps) {
  const sym = symbol.toUpperCase();
  const bars = useSymbolBars(sym, { lookbackMinutes });
  const trades = useTrades({ symbol: sym, limit: 100 });

  const data: TradeChartPoint[] = useMemo(
    () =>
      (bars.data?.bars ?? []).map((b) => ({ ts: b.ts, close: b.close })),
    [bars.data],
  );

  const markers: TradeChartMarker[] = useMemo(() => {
    const out: TradeChartMarker[] = [];
    for (const t of trades.data ?? []) {
      if (t.entry_time) {
        out.push({
          ts: t.entry_time,
          kind: entryMarkerKind(t.side),
          label: `${t.side} ${t.qty}`,
        });
      }
      if (t.exit_time) {
        const reason = (t.reason ?? "").toUpperCase();
        const kind = reason.includes("STOP")
          ? "SELL_STOP"
          : reason.includes("TARGET")
          ? "SELL_TARGET"
          : "SELL_TIME";
        const pnl = typeof t.pnl === "number" ? t.pnl : null;
        const lbl =
          pnl == null
            ? reason || "EXIT"
            : `${pnl >= 0 ? "+" : ""}${pnl.toFixed(2)}`;
        out.push({ ts: t.exit_time, kind, label: lbl });
      }
    }
    return out;
  }, [trades.data]);

  const lastClose = data.length > 0 ? data[data.length - 1]?.close : null;
  const firstClose = data.length > 0 ? data[0]?.close : null;
  const change =
    lastClose != null && firstClose != null
      ? ((lastClose - firstClose) / firstClose) * 100
      : null;
  const status = bars.data?.status ?? "loading";

  return (
    <Panel
      title={sym}
      meta={
        <span style={{ display: "inline-flex", gap: 6, alignItems: "baseline" }}>
          {lastClose != null ? (
            <span
              className="num"
              style={{
                fontFamily: "var(--font-mono)",
                fontSize: "var(--fs-sm)",
                color: "var(--text-primary)",
                fontWeight: 600,
              }}
            >
              {fmtPrice(lastClose)}
            </span>
          ) : null}
          {change != null ? (
            <span
              className={`num ${signClass(change)}`}
              style={{ fontSize: "var(--fs-xs)" }}
            >
              {change >= 0 ? "+" : ""}
              {change.toFixed(2)}%
            </span>
          ) : null}
          <Pill variant={trades.data?.length ? "ok" : "neutral"}>
            {trades.data?.length ?? 0}
          </Pill>
        </span>
      }
    >
      {data.length === 0 ? (
        <div
          style={{
            height,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
          }}
        >
          {status === "ok"
            ? "No bars yet — bot hasn't priced this symbol."
            : status === "loading"
            ? "Loading bars…"
            : "No data."}
        </div>
      ) : (
        <TradeChart
          data={data}
          markers={markers}
          height={height}
          compact={compact}
        />
      )}
    </Panel>
  );
}
