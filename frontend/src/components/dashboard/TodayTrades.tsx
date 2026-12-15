/**
 * TodayTrades — closed trades that happened today, oldest at bottom.
 *
 * Compact 5-column table. Used as the "what just happened" record below
 * the Open Positions panel.
 */
import React, { useMemo } from "react";
import { Panel, Pill } from "../primitives";
import { EmptyHint } from "../primitives/EmptyHint";
import { useTrades } from "../../lib/hooks/useTrades";
import {
  exitReasonLabel,
  fmtMoney,
  fmtPrice,
  fmtTimeLocal,
  isOutsideMarketHours,
  outOfHoursNote,
  signClass,
} from "../../lib/format";
import type { Trade } from "../../types/api";

export interface TodayTradesProps {
  /** Click handler — receives the row's full trade so the parent can
   *  open a TradeChartModal. */
  onSelectTrade?: (t: Trade) => void;
}

export function TodayTrades({ onSelectTrade }: TodayTradesProps = {}) {
  const { data, error, isLoading } = useTrades(
    { limit: 200 },
    { refetchIntervalMs: 4000 },
  );

  const todays = useMemo(() => {
    if (!data) return [];
    const now = new Date();
    const startOfDay = new Date(
      now.getFullYear(),
      now.getMonth(),
      now.getDate(),
    ).getTime();
    return data
      .filter((t) => t.entry_time && new Date(t.entry_time).getTime() >= startOfDay)
      .slice(0, 50);
  }, [data]);

  return (
    <Panel
      title="TODAY'S TRADES (incl. baseline)"
      meta={
        <span
          style={{
            display: "inline-flex",
            gap: "var(--sp-2)",
            alignItems: "baseline",
          }}
        >
          <span className="label" style={{ color: "var(--text-tertiary)" }}>
            {isLoading ? "…" : `${todays.length}`}
          </span>
          {/* P.46.A.2 — one-click CSV export */}
          <a
            href="/api/export/csv?table=trades"
            download
            title="Export all trades to CSV"
            aria-label="Export trades as CSV"
            style={{
              fontSize: "10px",
              color: "var(--text-tertiary)",
              textDecoration: "none",
              padding: "2px 6px",
              border: "1px solid var(--border-subtle)",
              borderRadius: "var(--r-sm)",
              fontFamily: "var(--font-mono)",
              letterSpacing: "0.06em",
              textTransform: "uppercase",
            }}
          >
            ⤓ CSV
          </a>
        </span>
      }
      flush
    >
      {todays.length === 0 ? (
        error ? (
          <Empty>Waiting for backend…</Empty>
        ) : (
          <EmptyHint
            summary="No trades yet today."
            ctaKey="l"
            ctaLabel="Open Strategy Lab"
            trailing="to confirm at least one strategy is enabled."
          />
        )
      ) : (
        // P.45.V — scroll the 6-column table WITHIN its panel on a
        // very narrow viewport instead of overflowing the page; a
        // table cannot shrink below its content's intrinsic width.
        <div style={{ overflowX: "auto" }}>
        <table
          style={{
            width: "100%",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
            borderCollapse: "collapse",
          }}
        >
          <thead>
            <tr style={{ color: "var(--text-tertiary)" }}>
              <th scope="col" style={th("left")}>TIME (local)</th>
              <th scope="col" style={th("left")}>SYMBOL</th>
              <th scope="col" style={th("right")}>ENTRY</th>
              <th scope="col" style={th("right")}>EXIT</th>
              <th scope="col" style={th("right")}>P&L</th>
              <th scope="col" style={th("left")}>REASON</th>
            </tr>
          </thead>
          <tbody>
            {todays.map((t) => (
              <TradeRow key={t.id} trade={t} onSelectTrade={onSelectTrade} />
            ))}
          </tbody>
        </table>
        </div>
      )}
    </Panel>
  );
}

// P.50.C2 — memoized row: the table polls every 4s, but TanStack
// Query's structural sharing keeps unchanged Trade objects
// reference-stable, so identical rows skip re-rendering.
const TradeRow = React.memo(function TradeRow({
  trade: t,
  onSelectTrade,
}: {
  trade: Trade;
  onSelectTrade?: (t: Trade) => void;
}) {
  const pnl = t.pnl ?? 0;
  // P.87 — flag anything stamped outside 9:30–16:00 ET. The entry is
  // RTH-gated so the usual culprit is a time-limit/bookkeeping EXIT;
  // check the exit first so the note explains the right timestamp.
  const ahIso = t.exit_time && isOutsideMarketHours(t.exit_time)
    ? t.exit_time
    : isOutsideMarketHours(t.entry_time)
      ? t.entry_time
      : null;
  return (
    <tr
      onClick={onSelectTrade ? () => onSelectTrade(t) : undefined}
      style={{
        borderTop: "1px solid var(--border-subtle)",
        cursor: onSelectTrade ? "pointer" : "default",
      }}
      title={onSelectTrade ? "Click for chart + details" : undefined}
    >
      <td
        style={td("left", "var(--text-tertiary)")}
        title="All times shown in your computer's local time"
      >
        {fmtTimeLocal(t.entry_time, { suffix: false })}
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
      </td>
      <td style={td("left")}>
        <span style={{ color: t.side === "BUY" ? "var(--pos)" : "var(--neg)" }}>
          {t.side}{" "}
        </span>
        <span style={{ color: "var(--text-primary)" }}>
          {t.symbol}
        </span>
        {t.source === "BASELINE" && (
          <span style={{ marginLeft: 6 }} data-testid="baseline-pill">
            <Pill variant="warn">BASELINE</Pill>
          </span>
        )}
      </td>
      <td style={td("right")}>{fmtPrice(t.entry_price)}</td>
      <td style={td("right")}>
        {t.exit_price != null ? fmtPrice(t.exit_price) : "—"}
      </td>
      <td className={`num ${signClass(pnl)}`} style={td("right")}>
        {t.exit_price != null ? fmtMoney(pnl) : "open"}
      </td>
      <td style={td("left", "var(--text-tertiary)")}>
        {exitReasonLabel(t.reason)}
      </td>
    </tr>
  );
});

function Empty({ children }: { children: React.ReactNode }) {
  return (
    <div
      style={{
        padding: "var(--sp-4)",
        color: "var(--text-tertiary)",
        fontSize: "var(--fs-xs)",
        textAlign: "center",
      }}
    >
      {children}
    </div>
  );
}

const th = (align: "left" | "right"): React.CSSProperties => ({
  textAlign: align,
  padding: "6px var(--sp-3)",
  fontSize: "var(--fs-xs)",
  letterSpacing: "0.06em",
  textTransform: "uppercase",
  fontWeight: 500,
});
const td = (
  align: "left" | "right",
  color: string = "var(--text-secondary)",
): React.CSSProperties => ({
  textAlign: align,
  padding: "5px var(--sp-3)",
  color,
});
