/**
 * PositionsTable — open positions, mark-to-market, sortable.
 *
 * Bound to the Zustand store's `positions` slice — the POSITIONS WS topic
 * upserts rows in real time. No REST hydration needed: positions are
 * ephemeral and the engine emits a snapshot on connect.
 */
import { useMemo } from "react";
import type { ColumnDef } from "@tanstack/react-table";
import { DataGrid } from "../primitives";
import { fmtMoney, fmtPct, fmtPrice, signClass } from "../../lib/format";
import type { PositionsEvent } from "../../types/ws";
import { useStore, selectPositions } from "../../lib/store";

export function PositionsTable({ height = 280 }: { height?: number }) {
  const positionsMap = useStore(selectPositions);
  const positions = useMemo(
    () => Object.values(positionsMap),
    [positionsMap],
  );

  const columns = useMemo<ColumnDef<PositionsEvent>[]>(
    () => [
      {
        id: "symbol",
        header: "SYMBOL",
        accessorKey: "symbol",
        size: 90,
        cell: ({ getValue }) => <strong>{String(getValue())}</strong>,
      },
      {
        id: "qty",
        header: "QTY",
        accessorKey: "qty",
        size: 80,
        cell: ({ getValue }) => (
          <span className="num">{getValue<number>()}</span>
        ),
      },
      {
        id: "entry",
        header: "ENTRY",
        accessorKey: "entry_price",
        size: 90,
        cell: ({ getValue }) => (
          <span className="num">{fmtPrice(getValue<number>())}</span>
        ),
      },
      {
        id: "current",
        header: "MARK",
        accessorKey: "current_price",
        size: 90,
        cell: ({ getValue }) => (
          <span className="num">{fmtPrice(getValue<number>())}</span>
        ),
      },
      {
        id: "upnl",
        header: "U-P&L",
        accessorKey: "unrealized_pnl",
        size: 110,
        cell: ({ getValue }) => {
          const v = getValue<number>();
          return (
            <span className={`num ${signClass(v)}`}>{fmtMoney(v)}</span>
          );
        },
      },
      {
        id: "upnl_pct",
        header: "%",
        accessorKey: "unrealized_pnl_pct",
        size: 90,
        cell: ({ getValue }) => {
          const v = getValue<number>();
          return (
            <span className={`num ${signClass(v)}`}>{fmtPct(v)}</span>
          );
        },
      },
    ],
    [],
  );

  return (
    <DataGrid
      columns={columns}
      data={positions}
      rowKey={(p) => p.symbol}
      height={height}
      emptyMessage="NO POSITIONS"
    />
  );
}
