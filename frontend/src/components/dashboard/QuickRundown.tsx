/**
 * QuickRundown — top-of-dashboard digest panel (P.32).
 *
 * The operator's 60-second situational-awareness snapshot. Mirrors the
 * Bloomberg-terminal "snapshot" pattern: vital stats on the left, live
 * stock charts on the right.
 *
 * Mode-aware:
 *   - DEMO  → header reads "QUICK RUNDOWN · DEMO" with an amber tone
 *   - PAPER → "QUICK RUNDOWN · PAPER"
 *   - LIVE  → "QUICK RUNDOWN · LIVE" with a red tone
 *
 * What's shown:
 *   Stats column (left, ~280px wide):
 *     - Today's P&L (large, sign-coloured): this system's by default, the
 *       whole account's when Settings → Header P/L says so (P.99)
 *     - Win Rate
 *     - Trades Count
 *     - Profit Factor
 *     - Max Drawdown %
 *     - Open Positions count
 *
 *   Chart column (right, fluid):
 *     - Up to 3 candlestick (OHLC) charts of currently-active symbols
 *     - Falls back to a single empty-state hint when no symbols active
 *
 * Slots above WelcomeCard, below DemoReminderBanner. See Dashboard.tsx.
 */
import { useMemo } from "react";
import { EmptyPlaceholder, Panel, Pill, StatBlock } from "../primitives";
import { SymbolCandleChart } from "../charts/SymbolCandleChart";
import { entryMarkerKind, type TradeChartMarker } from "../charts/TradeChart";
import { useAccount } from "../../lib/hooks/useAccount";
import { useKpis } from "../../lib/hooks/useKpis";
import { useMode } from "../../lib/hooks/useMode";
import { usePnlScope } from "../../lib/hooks/usePnlScope";
import { useSystemPnl } from "../../lib/hooks/useSystemPnl";
import { useTrades } from "../../lib/hooks/useTrades";
import {
  useActiveSymbols,
  useSymbolBars,
} from "../../lib/hooks/useSymbolBars";
import { fmtMoney, fmtPct, signClass } from "../../lib/format";
// signClass used by SymbolMiniCandle for the per-symbol pct change pill

export function QuickRundown() {
  const { data: modeData } = useMode();
  const { data: kpis } = useKpis("today");
  const { data: openTrades } = useTrades(
    { status: "OPEN", limit: 50 },
    { refetchIntervalMs: 5000 },
  );
  const { data: activeSymbols } = useActiveSymbols({ refetchIntervalMs: 5000 });

  const mode = (modeData?.current ?? "DEMO").toUpperCase();
  const isDemo = mode === "DEMO";
  const isLive = mode === "LIVE";

  // P.99 — the headline tile follows the header's scope switch: this
  // system's result today by default, the whole account's otherwise. An
  // unknown figure reads "—", never $0.
  const [scope] = usePnlScope();
  const system = useSystemPnl();
  const { data: account } = useAccount();
  const isSystem = scope === "system";
  const todayValue: number | null = isSystem
    ? system.today
    : account?.available === true
      ? account.today_pnl
      : null;

  // Stats
  const trades = kpis?.trades ?? 0;
  const winRate = kpis?.win_rate ?? 0;
  const profitFactor = kpis?.profit_factor ?? 0;
  const maxDd = kpis?.max_drawdown_pct ?? 0;
  const openCount = (openTrades ?? []).length;

  // Top-3 active symbols by trade count (with fallback to the symbols
  // currently in OpenPositions if /api/active-symbols hasn't responded
  // yet — gives the operator fastest possible first-paint).
  const topSymbols = useMemo<string[]>(() => {
    const fromActive = (activeSymbols?.symbols ?? [])
      .slice()
      .sort((a, b) => (b.trades + b.open) - (a.trades + a.open))
      .map((s) => s.symbol)
      .slice(0, 3);
    if (fromActive.length > 0) return fromActive;
    const seen = new Set<string>();
    const fromOpen: string[] = [];
    for (const t of openTrades ?? []) {
      if (!seen.has(t.symbol)) {
        seen.add(t.symbol);
        fromOpen.push(t.symbol);
      }
      if (fromOpen.length >= 3) break;
    }
    return fromOpen;
  }, [activeSymbols, openTrades]);

  return (
    <div data-tour="quick-rundown">
    <Panel
      title={`QUICK RUNDOWN · ${mode}`}
      meta={
        <Pill
          variant={isLive ? "err" : isDemo ? "warn" : "info"}
          dot
        >
          {isDemo ? "VIRTUAL" : isLive ? "REAL MONEY" : "PAPER"}
        </Pill>
      }
    >
      <div
        data-rundown-grid
        style={{
          display: "grid",
          gridTemplateColumns: "minmax(240px, 280px) minmax(0, 1fr)",
          gap: "var(--sp-3)",
        }}
      >
        {/* LEFT — stats column */}
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: "var(--sp-2)",
          }}
        >
          {/* Hero P&L */}
          <StatBlock
            label={isSystem ? "This system · today" : "Whole account · today"}
            value={todayValue === null ? "—" : fmtMoney(todayValue)}
            signal={todayValue}
            sub={
              isSystem
                ? `${system.todayClosedCount} closed today${isDemo ? " (virtual)" : ""}`
                : `whole broker account${account?.shared_key ? " · shared key" : ""}`
            }
            size="lg"
          />

          {/* Sub-stat grid (2 cols × 2 rows) */}
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "1fr 1fr",
              gap: "var(--sp-2)",
            }}
          >
            <StatBlock
              label="Win Rate"
              value={trades === 0 ? "—" : fmtPct(winRate)}
              size="sm"
            />
            <StatBlock
              label="Profit Factor"
              value={trades === 0 ? "—" : profitFactor.toFixed(2)}
              size="sm"
            />
            <StatBlock
              label="Max Drawdown"
              value={trades === 0 ? "—" : fmtPct(maxDd)}
              tone={maxDd > 0 ? "neg" : "neutral"}
              size="sm"
            />
            <StatBlock
              label="Open Positions"
              value={`${openCount}`}
              size="sm"
            />
          </div>
        </div>

        {/* RIGHT — candlestick mini-charts */}
        <div
          style={{
            display: "grid",
            gridTemplateColumns:
              topSymbols.length > 0
                ? `repeat(${topSymbols.length}, minmax(0, 1fr))`
                : "1fr",
            gap: "var(--sp-2)",
            minWidth: 0,
          }}
        >
          {topSymbols.length === 0 ? (
            <EmptyChart isDemo={isDemo} />
          ) : (
            topSymbols.map((sym) => (
              <SymbolMiniCandle key={sym} symbol={sym} />
            ))
          )}
        </div>
      </div>
    </Panel>
    </div>
  );
}

function EmptyChart({ isDemo }: { isDemo: boolean }) {
  return (
    <EmptyPlaceholder
      icon="📈"
      headline="No positions yet"
      hint={
        isDemo
          ? "Charts appear here as the bot opens its first virtual position."
          : "Charts appear here as positions open."
      }
      minHeight={160}
    />
  );
}

function SymbolMiniCandle({ symbol }: { symbol: string }) {
  const sym = symbol.toUpperCase();
  const bars = useSymbolBars(sym, { lookbackMinutes: 120, refetchIntervalMs: 5000 });
  const trades = useTrades({ symbol: sym, limit: 50 }, { refetchIntervalMs: 5000 });

  const candles = useMemo(
    () =>
      (bars.data?.bars ?? []).map((b) => ({
        ts: b.ts,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
      })),
    [bars.data],
  );

  const markers: TradeChartMarker[] = useMemo(() => {
    const out: TradeChartMarker[] = [];
    for (const t of trades.data ?? []) {
      if (t.entry_time) {
        out.push({ ts: t.entry_time, kind: entryMarkerKind(t.side) });
      }
      if (t.exit_time) {
        const reason = (t.reason ?? "").toUpperCase();
        const kind: TradeChartMarker["kind"] = reason.includes("TARGET")
          ? "SELL_TARGET"
          : reason.includes("STOP")
          ? "SELL_STOP"
          : "SELL_TIME";
        out.push({ ts: t.exit_time, kind });
      }
    }
    return out;
  }, [trades.data]);

  const last = candles[candles.length - 1];
  const first = candles[0];
  const pctChange =
    first && last && first.close > 0
      ? ((last.close - first.close) / first.close) * 100
      : 0;

  // P.36 — clicking the most-recent trade for the symbol opens the
  // TradeChartModal so the operator can drill into entry/exit + reason.
  const mostRecentTrade = useMemo(() => {
    const list = trades.data ?? [];
    if (list.length === 0) return null;
    // Trades hook orders by entry_time DESC by default — first is newest.
    return list[0]!;
  }, [trades.data]);
  const onTileClick = mostRecentTrade
    ? () =>
        window.dispatchEvent(
          new CustomEvent("tra:open-trade-modal", {
            detail: mostRecentTrade,
          }),
        )
    : undefined;

  return (
    <div
      onClick={onTileClick}
      role={onTileClick ? "button" : undefined}
      tabIndex={onTileClick ? 0 : undefined}
      onKeyDown={(e) => {
        if (onTileClick && (e.key === "Enter" || e.key === " ")) {
          e.preventDefault();
          onTileClick();
        }
      }}
      title={
        mostRecentTrade
          ? `Click to open ${sym} trade detail`
          : `${sym} — no trades yet`
      }
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 2,
        minWidth: 0,
        border: "1px solid var(--border-subtle)",
        cursor: onTileClick ? "pointer" : "default",
        transition: "border-color 120ms ease",
      }}
      onMouseEnter={(e) => {
        if (onTileClick) {
          (e.currentTarget as HTMLDivElement).style.borderColor =
            "var(--cyan)";
        }
      }}
      onMouseLeave={(e) => {
        if (onTileClick) {
          (e.currentTarget as HTMLDivElement).style.borderColor =
            "var(--border-subtle)";
        }
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
          padding: "4px var(--sp-2)",
          borderBottom: "1px solid var(--border-subtle)",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
        }}
      >
        <span style={{ color: "var(--text-primary)", fontWeight: 600 }}>
          {sym}
        </span>
        <span className={`num ${signClass(pctChange)}`}>
          {pctChange >= 0 ? "+" : ""}
          {pctChange.toFixed(2)}%
        </span>
      </div>
      {candles.length === 0 ? (
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            height: 140,
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
          }}
        >
          loading bars…
        </div>
      ) : (
        <SymbolCandleChart data={candles} markers={markers} height={140} />
      )}
    </div>
  );
}
