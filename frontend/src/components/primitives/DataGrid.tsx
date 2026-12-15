/**
 * DataGrid — thin wrapper over @tanstack/react-table + react-virtual.
 *
 * Per plan §10 perf rules + Step 44 tuning:
 *   - useMemo on columns/data (callers responsible for stable refs)
 *   - sortingFn: 'basic' for numeric columns (10× faster than localeCompare)
 *     — applied automatically when a column's first non-null value is a number
 *   - skip getFacetedRowModel (not used here; just absent)
 *   - columnResizeMode: 'onEnd'
 *   - estimateSize fixed (not measured) for stable virtualization at 100k rows
 *   - overscan ramps with row count (12 default, 30 over 5k rows)
 *
 * Virtualization kicks in automatically when rows.length > virtualizeThreshold
 * (default 200). Below that we render normally — virtualization adds DOM
 * overhead that only pays off above ~200 rows.
 */
import { useMemo, useRef } from "react";
import {
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table";
import { useVirtualizer } from "@tanstack/react-virtual";

export interface DataGridProps<TRow> {
  columns: ColumnDef<TRow, any>[];
  data: TRow[];
  rowKey: (row: TRow, index: number) => string;
  sorting?: SortingState;
  onSortingChange?: (s: SortingState) => void;
  rowHeight?: number;
  /** Render the header row sticky at top. */
  stickyHeader?: boolean;
  emptyMessage?: string;
  virtualizeThreshold?: number;
  onRowClick?: (row: TRow) => void;
  className?: string;
  /** Total grid height in px. Required for virtualization. */
  height?: number;
}

export function DataGrid<TRow>({
  columns,
  data,
  rowKey,
  sorting,
  onSortingChange,
  rowHeight = 22,
  stickyHeader = true,
  emptyMessage = "No data.",
  virtualizeThreshold = 200,
  onRowClick,
  className,
  height,
}: DataGridProps<TRow>) {
  // Step 44: auto-apply sortingFn 'basic' to numeric columns. We sniff the
  // first row's accessor value; if it's a number we treat the column as
  // numeric and use basic-comparator (10× faster than alphanumeric default).
  const tunedColumns = useMemo<ColumnDef<TRow, unknown>[]>(() => {
    if (!data.length) return columns as ColumnDef<TRow, unknown>[];
    return columns.map((c) => {
      // Already explicitly set — respect caller.
      if ((c as { sortingFn?: unknown }).sortingFn) return c as ColumnDef<TRow, unknown>;
      const ak = (c as { accessorKey?: keyof TRow }).accessorKey;
      if (ak === undefined) return c as ColumnDef<TRow, unknown>;
      const sample = data[0]?.[ak] as unknown;
      const isNumeric = typeof sample === "number";
      if (!isNumeric) return c as ColumnDef<TRow, unknown>;
      return { ...(c as ColumnDef<TRow, unknown>), sortingFn: "basic" };
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [columns, data.length === 0]);

  const table = useReactTable<TRow>({
    columns: tunedColumns,
    data,
    state: { sorting: sorting ?? [] },
    onSortingChange: onSortingChange
      ? (updater) => {
          const next =
            typeof updater === "function"
              ? updater(sorting ?? [])
              : updater;
          onSortingChange(next);
        }
      : undefined,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    columnResizeMode: "onEnd",
  });

  const rows = table.getRowModel().rows;
  const virtualize = rows.length > virtualizeThreshold;
  const scrollRef = useRef<HTMLDivElement>(null);

  // Overscan ramps with row count: more leeway when the user scrolls a
  // 100k-row list with a fast wheel.
  const overscan = rows.length > 5_000 ? 30 : rows.length > 1_000 ? 20 : 12;

  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => rowHeight,
    overscan,
    enabled: virtualize,
  });

  const headerEls = useMemo(
    () => table.getHeaderGroups(),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [columns, sorting],
  );

  return (
    <div
      ref={scrollRef}
      className={["datagrid", className].filter(Boolean).join(" ")}
      style={{
        height: height ?? "100%",
        overflow: "auto",
        position: "relative",
        background: "var(--bg-panel)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-md)",
      }}
    >
      <table
        style={{
          width: "100%",
          tableLayout: "fixed",
          fontSize: "var(--fs-sm)",
          borderCollapse: "separate",
          borderSpacing: 0,
        }}
      >
        <thead
          style={{
            position: stickyHeader ? "sticky" : "static",
            top: 0,
            zIndex: 1,
            background: "var(--bg-panel-elevated)",
          }}
        >
          {headerEls.map((hg) => (
            <tr key={hg.id}>
              {hg.headers.map((h) => {
                const sortDir = h.column.getIsSorted();
                return (
                  <th
                    key={h.id}
                    style={{
                      textAlign: "left",
                      padding: "6px var(--sp-2)",
                      fontSize: "var(--fs-xs)",
                      letterSpacing: "0.06em",
                      textTransform: "uppercase",
                      color: "var(--text-tertiary)",
                      fontWeight: 600,
                      borderBottom: "1px solid var(--border-default)",
                      cursor: h.column.getCanSort() ? "pointer" : "default",
                      userSelect: "none",
                      whiteSpace: "nowrap",
                      width: h.getSize(),
                    }}
                    onClick={h.column.getToggleSortingHandler()}
                  >
                    {flexRender(h.column.columnDef.header, h.getContext())}
                    {sortDir === "asc"
                      ? " ▲"
                      : sortDir === "desc"
                      ? " ▼"
                      : ""}
                  </th>
                );
              })}
            </tr>
          ))}
        </thead>

        {virtualize ? (
          <tbody
            style={{
              display: "block",
              height: virtualizer.getTotalSize(),
              position: "relative",
            }}
          >
            {virtualizer.getVirtualItems().map((vi) => {
              const row = rows[vi.index];
              if (!row) return null;
              return (
                <tr
                  key={rowKey(row.original, vi.index)}
                  data-index={vi.index}
                  onClick={() => onRowClick?.(row.original)}
                  style={{
                    position: "absolute",
                    top: 0,
                    left: 0,
                    width: "100%",
                    height: rowHeight,
                    transform: `translateY(${vi.start}px)`,
                    display: "table",
                    tableLayout: "fixed",
                    background:
                      vi.index % 2 === 0
                        ? "var(--bg-panel)"
                        : "var(--bg-row-stripe)",
                    cursor: onRowClick ? "pointer" : "default",
                  }}
                >
                  {row.getVisibleCells().map((cell) => (
                    <td
                      key={cell.id}
                      style={{
                        padding: "0 var(--sp-2)",
                        whiteSpace: "nowrap",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        width: cell.column.getSize(),
                      }}
                    >
                      {flexRender(
                        cell.column.columnDef.cell,
                        cell.getContext(),
                      )}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        ) : (
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td
                  colSpan={table.getAllLeafColumns().length}
                  style={{
                    padding: "var(--sp-6)",
                    textAlign: "center",
                    color: "var(--text-tertiary)",
                  }}
                >
                  {emptyMessage}
                </td>
              </tr>
            ) : (
              rows.map((row, idx) => (
                <tr
                  key={rowKey(row.original, idx)}
                  onClick={() => onRowClick?.(row.original)}
                  style={{
                    background:
                      idx % 2 === 0
                        ? "var(--bg-panel)"
                        : "var(--bg-row-stripe)",
                    cursor: onRowClick ? "pointer" : "default",
                  }}
                >
                  {row.getVisibleCells().map((cell) => (
                    <td
                      key={cell.id}
                      style={{
                        padding: "4px var(--sp-2)",
                        height: rowHeight,
                        whiteSpace: "nowrap",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        width: cell.column.getSize(),
                      }}
                    >
                      {flexRender(
                        cell.column.columnDef.cell,
                        cell.getContext(),
                      )}
                    </td>
                  ))}
                </tr>
              ))
            )}
          </tbody>
        )}
      </table>
    </div>
  );
}
