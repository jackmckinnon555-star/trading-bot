/**
 * AnalyticsPage — KPI strip + 6 charts (Step 24).
 *
 * Layout:
 *   ┌─ KPI bar ─────────────────────────────────────┐
 *   │                                                 │
 *   │ ┌─ Equity ─────────┐  ┌─ P&L Distribution ──┐ │
 *   │ │                  │  │                     │ │
 *   │ └──────────────────┘  └─────────────────────┘ │
 *   │                                                 │
 *   │ ┌─ Signal Performance (full-width) ───────────┐ │
 *   │ └─────────────────────────────────────────────┘ │
 *   │                                                 │
 *   │ ┌─ Duration Scatter ┐ ┌─ Regime ┐ ┌─ Hourly ┐ │
 *   │ └───────────────────┘ └─────────┘ └─────────┘ │
 *   └─────────────────────────────────────────────────┘
 *
 * P.78.A5 — every chart renders REAL data: the equity curve from
 * `/api/analytics/equity-curve` and the five trade panels from
 * `/api/trades` (CLOSED, last 30 days, incl. baseline) reduced through
 * lib/analytics_aggregations. The synthetic fixtures that previously
 * filled all six panels are deleted; when a panel has no rows it shows
 * an honest empty state — never sample data.
 */
import { useMemo } from "react";
import { KpiBar, Panel } from "../components/primitives";
import { EmptyHint } from "../components/primitives/EmptyHint";
import { useKpis } from "../lib/hooks/useKpis";
import { useTrades } from "../lib/hooks/useTrades";
import { useEquityCurve } from "../lib/hooks/useEquityCurve";
import { fmtMoney, fmtPct, fmtCount, fmtRegime } from "../lib/format";
import {
  closedTradePnls,
  durationVsPnl,
  perfByTag,
  pnlByHour,
  pnlByRegime,
} from "../lib/analytics_aggregations";

import {
  EquityCurveLightweight,
  type LwEquityPoint,
} from "../components/charts/EquityCurveLightweight";
import { PnlDistribution } from "../components/charts/PnlDistribution";
import { SignalPerformance } from "../components/charts/SignalPerformance";
import { DurationScatter } from "../components/charts/DurationScatter";
import { RegimeBars } from "../components/charts/RegimeBars";
import { HourlyBars } from "../components/charts/HourlyBars";

/** Window for the five trade-derived panels (matches the page's
 *  long-standing "last 30d" label). */
const TRADE_WINDOW_DAYS = 30;

/** The signal-performance chart has a fixed height — cap the row count
 *  so tag labels stay readable. */
const MAX_TAG_ROWS = 16;

const NO_TRADES_MSG = "No closed trades in this window yet.";

export default function AnalyticsPage() {
  const { data, isLoading } = useKpis("today");

  // P.78.A5 — real bot equity curve (cumulative realized P&L from the
  // trades repo), same "today" window the panel label always claimed.
  const eq = useEquityCurve("today");
  const equityData = useMemo(() => {
    const pts = eq.data ?? [];
    let peak = -Infinity;
    const out: LwEquityPoint[] = [];
    for (const p of pts) {
      peak = Math.max(peak, p.bot);
      out.push({
        ts: p.ts,
        equity: p.bot,
        drawdown: Math.round(Math.min(0, p.bot - peak) * 100) / 100,
      });
    }
    return out;
  }, [eq.data]);

  // P.78.A5 — one CLOSED-trades fetch feeds all five trade panels.
  // `from` is computed once per mount so the React Query key stays
  // stable (a per-render timestamp would refetch forever).
  const from = useMemo(
    () =>
      new Date(Date.now() - TRADE_WINDOW_DAYS * 86_400_000).toISOString(),
    [],
  );
  const tradesQ = useTrades({
    status: "CLOSED",
    from,
    limit: 1000,
    include_baseline: true,
  });
  const trades = tradesQ.data;

  const pnls = useMemo(() => closedTradePnls(trades ?? []), [trades]);
  const tagRows = useMemo(() => {
    const rows = perfByTag(trades ?? []);
    if (rows.length <= MAX_TAG_ROWS) return rows;
    // P.78.A5 — keep the largest-|P&L| tags (biggest winners AND losers),
    // preserving the net-P&L-descending display order.
    const keep = new Set(
      [...rows]
        .sort((a, b) => Math.abs(b.pnl) - Math.abs(a.pnl))
        .slice(0, MAX_TAG_ROWS),
    );
    return rows.filter((r) => keep.has(r));
  }, [trades]);
  const durations = useMemo(() => durationVsPnl(trades ?? []), [trades]);
  const regimeRows = useMemo(
    () =>
      // P.78.A5 — raw regime keys from the aggregation; fmtRegime turns
      // the detector's honest "UNKNOWN" into "Not yet classified" so it
      // reads as a state, not an error.
      pnlByRegime(trades ?? []).map((r) => ({
        ...r,
        regime: fmtRegime(r.regime).label,
      })),
    [trades],
  );
  const hourlyRows = useMemo(() => pnlByHour(trades ?? []), [trades]);

  const tradesEmptyMsg = tradesQ.isLoading
    ? "Loading closed trades…"
    : NO_TRADES_MSG;
  const windowLabel = <span className="label">last 30d</span>;

  // P.79 F14 — the five trade panels fetch a hard cap of TRADES_CAP CLOSED
  // rows. When the window genuinely has more, the panels silently reflect
  // only the most-recent cap — say so instead of implying a complete 30-day
  // view.
  const TRADES_CAP = 1000;
  const tradesTruncated = (trades?.length ?? 0) >= TRADES_CAP;

  // 6-KPI strip per LinkedIn screenshot — drop AVG SLIP, keep the order
  // TOTAL TRADES → WIN RATE → PROFIT FACTOR → SHARPE RATIO → MAX DRAWDOWN
  // → TOTAL P&L. Labels expanded to match the screenshot text.
  const items = [
    { key: "trades", label: "TOTAL TRADES", value: fmtCount(data?.trades ?? 0) },
    {
      key: "win",
      label: "WIN RATE",
      value: data ? fmtPct(data.win_rate * 100, 1) : "—",
      signal: data ? data.win_rate - 0.5 : 0,
    },
    {
      key: "pf",
      label: "PROFIT FACTOR",
      value: data ? data.profit_factor.toFixed(2) : "—",
      signal: data ? data.profit_factor - 1 : 0,
    },
    {
      key: "sharpe",
      label: "SHARPE RATIO",
      value: data ? data.sharpe.toFixed(2) : "—",
      signal: data?.sharpe,
    },
    {
      key: "dd",
      // P.68.C1 — max_drawdown_pct is a 0-1 ratio (peak-to-trough as a
      // fraction of peak), so it must render as a PERCENT, not as money:
      // a 5% drawdown was showing "-$0.05" via fmtMoney(0.05).
      label: "MAX DRAWDOWN",
      value: data ? fmtPct(-Math.abs(data.max_drawdown_pct * 100), 1) : "—",
      tone: "neg" as const,
    },
    {
      key: "pnl",
      label: "TOTAL P&L",
      value: data ? fmtMoney(data.total_pnl) : "—",
      signal: data?.total_pnl ?? 0,
    },
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
      {/* P.79 F13 — the KPI strip is sourced from useKpis("today"); the
          "TOTAL …" labels otherwise read as all-time. Make the window explicit
          so the numbers can't be mistaken for a lifetime total. */}
      <div
        className="label"
        data-testid="analytics-kpi-window"
        style={{ color: "var(--text-tertiary)" }}
      >
        Session KPIs · today
      </div>
      <KpiBar items={items} size="lg" />

      {/* P.79 F14 — the five trade panels below reflect only the most-recent
          {TRADES_CAP} closed trades; say so when the window has more. */}
      {tradesTruncated && (
        <div
          className="label"
          data-testid="analytics-trades-truncated"
          style={{ color: "var(--text-tertiary)" }}
        >
          Trade panels show the most recent {TRADES_CAP} closed trades in the
          last 30 days (older trades beyond the cap are not included).
        </div>
      )}

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "2fr 1fr",
          gap: "var(--sp-3)",
        }}
      >
        <Panel title="EQUITY CURVE" meta={<span className="label">today</span>}>
          <div data-testid="analytics-equity">
            {equityData.length <= 1 ? (
              <EmptyHint
                summary={
                  eq.isLoading ? "Loading equity curve…" : NO_TRADES_MSG
                }
              />
            ) : (
              <EquityCurveLightweight data={equityData} />
            )}
          </div>
        </Panel>
        <Panel title="P&L DISTRIBUTION (incl. baseline)" meta={windowLabel}>
          <div data-testid="analytics-pnl-distribution">
            {pnls.length === 0 ? (
              <EmptyHint summary={tradesEmptyMsg} />
            ) : (
              <PnlDistribution pnls={pnls} />
            )}
          </div>
        </Panel>
      </div>

      <Panel title="SIGNAL PERFORMANCE (incl. baseline)" meta={windowLabel}>
        <div data-testid="analytics-signal-performance">
          {tagRows.length === 0 ? (
            <EmptyHint summary={tradesEmptyMsg} />
          ) : (
            <SignalPerformance rows={tagRows} />
          )}
        </div>
      </Panel>

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "2fr 1fr 1fr",
          gap: "var(--sp-3)",
        }}
      >
        <Panel title="DURATION VS P&L (incl. baseline)" meta={windowLabel}>
          <div data-testid="analytics-duration">
            {durations.length === 0 ? (
              <EmptyHint summary={tradesEmptyMsg} />
            ) : (
              <DurationScatter data={durations} />
            )}
          </div>
        </Panel>
        <Panel title="REGIME (incl. baseline)" meta={windowLabel}>
          <div data-testid="analytics-regime">
            {regimeRows.length === 0 ? (
              <EmptyHint summary={tradesEmptyMsg} />
            ) : (
              <RegimeBars rows={regimeRows} />
            )}
          </div>
        </Panel>
        <Panel
          title="HOURLY (incl. baseline)"
          // P.78.A5 — buckets are ENTRY hour in Eastern Time (exchange
          // clock), converted from the stored UTC timestamps.
          meta={<span className="label">entry hour · ET · last 30d</span>}
        >
          <div data-testid="analytics-hourly">
            {hourlyRows.length === 0 ? (
              <EmptyHint summary={tradesEmptyMsg} />
            ) : (
              <HourlyBars rows={hourlyRows} />
            )}
          </div>
        </Panel>
      </div>

      {isLoading && (
        <div className="label" style={{ color: "var(--text-tertiary)" }}>
          Loading KPIs…
        </div>
      )}
    </div>
  );
}
