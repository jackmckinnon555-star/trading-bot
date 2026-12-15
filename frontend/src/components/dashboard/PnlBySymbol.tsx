/**
 * PnlBySymbol — horizontal bar chart of net P&L per symbol for today's
 * closed trades.
 *
 * Operator question this answers at a glance: "Which trades worked,
 * which didn't?" Sorted descending so winners stack at top, losers at
 * bottom. Width is proportional to the largest absolute P&L.
 */
import { useMemo } from "react";
import { Panel } from "../primitives";
import { RefetchHint } from "../primitives/RefetchHint";
import { useTrades } from "../../lib/hooks/useTrades";
import { fmtMoney } from "../../lib/format";

interface SymbolRow {
  symbol: string;
  pnl: number;
  trades: number;
  wins: number;
}

export function PnlBySymbol() {
  const { data, error, isLoading, isFetching, refetch } = useTrades(
    { limit: 500 },
    { refetchIntervalMs: 5000 },
  );

  const rows = useMemo<SymbolRow[]>(() => {
    const trades = data ?? [];
    const startOfDay = new Date(
      new Date().getFullYear(),
      new Date().getMonth(),
      new Date().getDate(),
    ).getTime();
    const acc = new Map<string, SymbolRow>();
    for (const t of trades) {
      if (
        !t.entry_time
        || new Date(t.entry_time).getTime() < startOfDay
      ) {
        continue;
      }
      const cur = acc.get(t.symbol) ?? {
        symbol: t.symbol,
        pnl: 0,
        trades: 0,
        wins: 0,
      };
      cur.trades += 1;
      if (t.status === "CLOSED" && typeof t.pnl === "number") {
        cur.pnl += t.pnl;
        if (t.pnl > 0) cur.wins += 1;
      }
      acc.set(t.symbol, cur);
    }
    return Array.from(acc.values()).sort((a, b) => b.pnl - a.pnl);
  }, [data]);

  const maxAbs = useMemo(
    () => Math.max(1, ...rows.map((r) => Math.abs(r.pnl))),
    [rows],
  );

  return (
    <Panel
      title="P&L BY SYMBOL — TODAY"
      meta={
        <span
          className="label"
          style={{ color: "var(--text-tertiary)" }}
        >
          {isLoading ? "…" : `${rows.length}`}
        </span>
      }
      flush
    >
      {rows.length === 0 ? (
        error ? (
          <RefetchHint
            message="Waiting for backend… (auto-retries every 5s)"
            onRetry={() => refetch()}
            pending={isFetching}
          />
        ) : (
          <Empty>
            No closed trades yet today. The bot trades every ~30s in DEMO;
            per-symbol P&L appears here as positions close.
          </Empty>
        )
      ) : (
        <ul
          style={{
            margin: 0,
            padding: "var(--sp-2) 0",
            listStyle: "none",
            display: "flex",
            flexDirection: "column",
            gap: 1,
            maxHeight: 280,
            overflowY: "auto",
          }}
        >
          {rows.map((r) => (
            <SymbolBar key={r.symbol} row={r} maxAbs={maxAbs} />
          ))}
        </ul>
      )}
    </Panel>
  );
}

function SymbolBar({ row, maxAbs }: { row: SymbolRow; maxAbs: number }) {
  const pct = Math.min(100, (Math.abs(row.pnl) / maxAbs) * 100);
  const color = row.pnl >= 0 ? "var(--pos)" : "var(--neg)";
  const winRate = row.trades > 0 ? (row.wins / row.trades) * 100 : 0;
  return (
    <li
      style={{
        display: "grid",
        // sym | bar | $value | trade-count
        gridTemplateColumns: "60px minmax(40px, 1fr) 80px 60px",
        gap: "var(--sp-2)",
        alignItems: "center",
        padding: "3px var(--sp-3)",
        fontFamily: "var(--font-mono)",
        fontSize: "var(--fs-xs)",
      }}
    >
      <span style={{ color: "var(--text-primary)", fontWeight: 600 }}>
        {row.symbol}
      </span>
      <div
        style={{
          background: "var(--bg-app)",
          height: 14,
          borderRadius: 2,
          overflow: "hidden",
          position: "relative",
        }}
      >
        <div
          style={{
            position: "absolute",
            left: row.pnl >= 0 ? "50%" : `${50 - pct / 2}%`,
            width: `${pct / 2}%`,
            height: "100%",
            background: color,
            transition: "width 200ms ease",
          }}
        />
        <div
          style={{
            position: "absolute",
            left: "50%",
            top: 0,
            bottom: 0,
            width: 1,
            background: "var(--border-subtle)",
          }}
        />
      </div>
      <span
        className="num"
        style={{
          color,
          textAlign: "right",
          fontWeight: 600,
        }}
      >
        {fmtMoney(row.pnl)}
      </span>
      <span
        style={{
          color: "var(--text-tertiary)",
          textAlign: "right",
          fontSize: "10px",
        }}
      >
        {row.trades}× · {winRate.toFixed(0)}%
      </span>
    </li>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return (
    <div
      style={{
        padding: "var(--sp-4)",
        color: "var(--text-tertiary)",
        fontSize: "var(--fs-xs)",
        textAlign: "center",
        minHeight: 180,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
      }}
    >
      {children}
    </div>
  );
}
