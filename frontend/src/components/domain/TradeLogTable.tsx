/**
 * TradeLogTable — virtualized trade list shared by PaperTradingPage and
 * AnalyticsPage's "RECENT TRADES" panel.
 *
 * Step 18 wires this against `/api/trades`. The TRADES WS topic invalidates
 * the query cache (Pattern A) which re-fetches and re-renders the list.
 */
import { useMemo } from "react";
import type { ColumnDef } from "@tanstack/react-table";
import { DataGrid, Pill } from "../primitives";
import type { Trade } from "../../types/api";
import {
  exitReasonLabel,
  fmtBps,
  fmtMoney,
  fmtPct,
  fmtPrice,
  fmtTimeLocal,
  isOutsideMarketHours,
  outOfHoursNote,
  signClass,
} from "../../lib/format";
import { reasonColor } from "../../lib/colors";

export interface TradeLogTableProps {
  trades: Trade[];
  isLoading?: boolean;
  onRowClick?: (t: Trade) => void;
  height?: number;
}

export function TradeLogTable({
  trades,
  isLoading,
  onRowClick,
  height = 480,
}: TradeLogTableProps) {
  const columns = useMemo<ColumnDef<Trade>[]>(
    () => [
      {
        id: "ts",
        header: "TIME",
        accessorKey: "entry_time",
        size: 140,
        // P.86 — `new Date(nakedIso).toLocaleTimeString()` looked like a
        // conversion but round-tripped the raw UTC digits (a bare ISO is
        // parsed as LOCAL time). P.87 — render in the PC's local time,
        // and flag anything stamped outside market hours with a per-row
        // explanation (usually a time-limit/bookkeeping exit).
        cell: ({ getValue, row }) => {
          const v = getValue<string>();
          const t = row.original;
          const ahIso = t.exit_time && isOutsideMarketHours(t.exit_time)
            ? t.exit_time
            : isOutsideMarketHours(v)
              ? v
              : null;
          return (
            <span
              style={{ color: "var(--text-tertiary)" }}
              title="Your computer's local time"
            >
              {fmtTimeLocal(v)}
              {ahIso != null && (
                <span
                  title={outOfHoursNote(ahIso, t.reason) ?? undefined}
                  style={{
                    marginLeft: 5,
                    padding: "0 4px",
                    fontSize: "9px",
                    letterSpacing: "0.06em",
                    color: "var(--amber, #f5a623)",
                    border: "1px solid var(--amber, #f5a623)",
                    borderRadius: "var(--r-sm)",
                    cursor: "help",
                  }}
                >
                  AH
                </span>
              )}
            </span>
          );
        },
      },
      {
        id: "symbol",
        header: "SYMBOL",
        accessorKey: "symbol",
        size: 80,
        cell: ({ getValue }) => (
          <strong>{String(getValue())}</strong>
        ),
      },
      {
        id: "side",
        header: "SIDE",
        accessorKey: "side",
        size: 60,
        cell: ({ getValue }) => {
          const v = String(getValue());
          return (
            <Pill variant={v === "BUY" ? "ok" : "err"}>{v}</Pill>
          );
        },
      },
      {
        id: "qty",
        header: "QTY",
        accessorKey: "qty",
        size: 70,
        cell: ({ getValue }) => (
          <span className="num">{getValue<number>()}</span>
        ),
        sortingFn: "basic",
      },
      {
        id: "entry",
        header: "ENTRY",
        accessorKey: "entry_price",
        size: 90,
        cell: ({ getValue }) => (
          <span className="num">{fmtPrice(getValue<number>() ?? null)}</span>
        ),
        sortingFn: "basic",
      },
      {
        id: "exit",
        header: "EXIT",
        accessorKey: "exit_price",
        size: 90,
        cell: ({ getValue }) => (
          <span className="num">{fmtPrice(getValue<number | null>() ?? null)}</span>
        ),
      },
      {
        id: "pnl",
        header: "P&L",
        accessorKey: "pnl",
        size: 100,
        cell: ({ getValue }) => {
          const v = getValue<number | null>();
          return (
            <span className={`num ${signClass(v)}`}>{fmtMoney(v)}</span>
          );
        },
        sortingFn: "basic",
      },
      {
        id: "pnl_pct",
        header: "%",
        accessorKey: "pnl_pct",
        size: 80,
        cell: ({ getValue }) => {
          const v = getValue<number | null>();
          return (
            <span className={`num ${signClass(v)}`}>{fmtPct(v)}</span>
          );
        },
        sortingFn: "basic",
      },
      {
        id: "score",
        header: "SCORE",
        accessorKey: "signal_score",
        size: 70,
        cell: ({ getValue }) => {
          const v = getValue<number | null>();
          return (
            <span className="num">{v != null ? v.toFixed(2) : "—"}</span>
          );
        },
        sortingFn: "basic",
      },
      {
        id: "tags",
        header: "TAGS",
        accessorKey: "signal_tags",
        size: 220,
        cell: ({ getValue }) => {
          const v = getValue<string[] | null>() || [];
          return (
            <span style={{ display: "inline-flex", gap: 4, flexWrap: "wrap" }}>
              {v.slice(0, 3).map((t, i) => (
                <Pill key={i} variant="neutral">
                  {t}
                </Pill>
              ))}
              {v.length > 3 && (
                <span style={{ color: "var(--text-tertiary)" }}>
                  +{v.length - 3}
                </span>
              )}
            </span>
          );
        },
      },
      {
        id: "reason",
        header: "REASON",
        accessorKey: "reason",
        size: 140,
        cell: ({ getValue }) => {
          const v = getValue<string | null>();
          // P.78.C5 — plain-English exit reason. A null reason stays in the
          // muted grey style ("no reason recorded"); known reasons keep
          // their reasonColor coding (color keyed off the raw enum).
          if (!v) {
            return (
              <span style={{ color: "var(--text-tertiary)" }}>
                {exitReasonLabel(v)}
              </span>
            );
          }
          return (
            <span style={{ color: reasonColor(v) }}>{exitReasonLabel(v)}</span>
          );
        },
      },
      {
        id: "slip",
        header: "SLIP",
        accessorKey: "slippage_bps",
        size: 80,
        cell: ({ getValue }) => {
          const v = getValue<number | null>();
          return <span className="num">{fmtBps(v)}</span>;
        },
      },
      {
        id: "status",
        header: "STATUS",
        accessorKey: "status",
        size: 90,
        cell: ({ getValue }) => {
          const v = String(getValue());
          const variant =
            v === "OPEN" ? "info" : v === "CLOSED" ? "ok" : "neutral";
          return <Pill variant={variant}>{v}</Pill>;
        },
      },
    ],
    [],
  );

  return (
    <DataGrid
      columns={columns}
      data={trades}
      rowKey={(t) => String(t.id)}
      onRowClick={onRowClick}
      height={height}
      emptyMessage={isLoading ? "Loading trades…" : "No trades yet."}
    />
  );
}
