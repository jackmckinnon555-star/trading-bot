/**
 * PaperTradingPage — pixel match to the LinkedIn screenshot.
 *
 * Layout (1440 viewport):
 *   ┌──────────── PAPER TRADING MODE — NOT REAL MONEY ────────────┐
 *   │ [Today] [Week] [Month] [All]                          [LIVE]│
 *   ├─ PERFORMANCE ─┬─ EQUITY CURVE (Bot/SPY/QQQ) ────────┬ tabs ─┤
 *   │ Win Rate       │                                       │ OPT  │
 *   │ Avg Win        │                                       │ LAB  │
 *   │ Avg Loss       │                                       │ TRN  │
 *   │ Profit Factor  ├─ TRADE LOG (180+ rows) ──────────────┤      │
 *   │ Sharpe         │ # / TIME / SYM / SIDE / ENTRY / EXIT │      │
 *   │ Max Drawdown   │   / P&L / P&L% / REASON              │      │
 *   │ Total Trades   │                                       │      │
 *   │ Unrealized P/L │                                       │      │
 *   │ Realized P/L   │                                       │      │
 *   │ Combined P/L   │                                       │      │
 *   └────────────────┴───────────────────────────────────────┴──────┘
 *
 * Real-time updates via the TRADES + KPI WS topics; React Query owns the
 * underlying data, the WS frame triggers invalidation (Pattern A).
 */
import { useEffect, useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Panel, Pill, StatBlock, Tabs } from "../components/primitives";
import { TradeLogTable } from "../components/domain/TradeLogTable";
import { OptimizationPanel } from "../components/domain/OptimizationPanel";
import { TrainingFeedbackPanel } from "../components/domain/TrainingFeedbackPanel";
import { AlgorithmLabPanel } from "../components/domain/AlgorithmLabPanel";
import { EquityCurveLightweight } from "../components/charts/EquityCurveLightweight";
import { useTrades } from "../lib/hooks/useTrades";
import { useKpis, KPI_KEY, type KpiWindow } from "../lib/hooks/useKpis";
import { useEquityCurve } from "../lib/hooks/useEquityCurve";
import { useMode } from "../lib/hooks/useMode";
import { fmtMoney, fmtPct, fmtCount } from "../lib/format";
import { subscribeFrames } from "../lib/ws";

type RailTab = "OPTIMIZATION" | "LAB" | "TRAINING";

const WINDOW_OPTIONS: Array<{ key: KpiWindow; label: string }> = [
  { key: "today", label: "Today" },
  { key: "week", label: "This Week" },
  { key: "month", label: "This Month" },
  { key: "all", label: "All Time" },
];

const SHOW_EXTERNAL_KEY = "tra:tradelog-show-external";

export default function PaperTradingPage() {
  const qc = useQueryClient();
  const [window, setWindow] = useState<KpiWindow>("today");
  const [activeTab, setActiveTab] = useState<RailTab>("OPTIMIZATION");
  // P.90 C12 — RECONCILED rows are EXTERNAL account activity (another
  // install / manual trades on the shared paper account, surfaced by the
  // reconciler so the account's moves are never invisible). They are not
  // this bot's decisions, so the operator can hide them. Default SHOW
  // (P.80's visibility posture); persisted across sessions.
  const [showExternal, setShowExternal] = useState<boolean>(() => {
    try {
      return localStorage.getItem(SHOW_EXTERNAL_KEY) !== "0";
    } catch {
      return true;
    }
  });
  const toggleExternal = () => {
    setShowExternal((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(SHOW_EXTERNAL_KEY, next ? "1" : "0");
      } catch {
        // localStorage unavailable — session-only toggle.
      }
      return next;
    });
  };

  const trades = useTrades({ limit: 200 }, { failFast: true });
  const kpis = useKpis(window);
  const mode = useMode({ failFast: true });
  const equityWindow =
    window === "today" ? "today" : window === "week" ? "1w" : window === "month" ? "1m" : "all";
  const equity = useEquityCurve(equityWindow);

  const isDemo = mode.data?.current === "DEMO";
  const isPaper = mode.data?.current !== "DEMO" && mode.data?.current !== "LIVE";

  useEffect(() => {
    const off = subscribeFrames((frame) => {
      if (frame.topic === "TRADES") {
        qc.invalidateQueries({ queryKey: ["trades"] });
        qc.invalidateQueries({ queryKey: KPI_KEY(window) });
      } else if (frame.topic === "KPI") {
        qc.invalidateQueries({ queryKey: ["kpis"] });
      }
    });
    return off;
  }, [qc, window]);

  const k = kpis.data;
  const unrealized = k?.unrealized_pnl ?? 0;
  const realized = k?.realized_pnl ?? 0;
  const combined = (k?.realized_pnl ?? 0) + (k?.unrealized_pnl ?? 0);

  // P.90 C12 — external (RECONCILED) rows filterable in the trade log.
  const allTrades = trades.data ?? [];
  const externalCount = useMemo(
    () =>
      allTrades.filter(
        (t) => t.source === "RECONCILED" || t.status === "RECONCILED",
      ).length,
    [allTrades],
  );
  const visibleTrades = useMemo(
    () =>
      showExternal
        ? allTrades
        : allTrades.filter(
            (t) => t.source !== "RECONCILED" && t.status !== "RECONCILED",
          ),
    [allTrades, showExternal],
  );

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
      {isPaper && <PaperBanner />}

      <DateChipRow active={window} onChange={setWindow} />

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "240px minmax(0, 1fr) 360px",
          gap: "var(--sp-3)",
          alignItems: "stretch",
        }}
      >
        {/* LEFT — vertical PERFORMANCE rail */}
        <Panel title="PERFORMANCE" flush>
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              gap: "var(--sp-2)",
              padding: "var(--sp-3)",
              minHeight: 0,
              overflowY: "auto",
            }}
          >
            <div
              style={{
                paddingBottom: "var(--sp-3)",
                borderBottom: "1px solid var(--border-subtle)",
              }}
            >
              <StatBlock
                label={isDemo ? "VIRTUAL WIN RATE" : "WIN RATE"}
                value={k ? fmtPct(k.win_rate * 100, 1) : "—"}
                signal={k ? k.win_rate - 0.5 : 0}
                size="lg"
                sub={k ? `${fmtCount(k.wins)}W / ${fmtCount(k.losses)}L` : ""}
              />
            </div>
            <StatBlock
              label="AVG WIN"
              value={k ? fmtMoney(k.avg_win) : "—"}
              tone="pos"
              size="sm"
              sub={k ? `${fmtCount(k.wins)} winning trades` : ""}
            />
            <StatBlock
              label="AVG LOSS"
              value={k ? fmtMoney(-Math.abs(k.avg_loss)) : "—"}
              tone="neg"
              size="sm"
              sub={k ? `${fmtCount(k.losses)} losing trades` : ""}
            />
            <StatBlock
              label="PROFIT FACTOR"
              value={k ? k.profit_factor.toFixed(2) : "—"}
              signal={k ? k.profit_factor - 1 : 0}
              size="sm"
              sub={k && k.profit_factor < 1 ? "WEAK" : ""}
            />
            <StatBlock
              label="SHARPE RATIO"
              value={k ? k.sharpe.toFixed(2) : "—"}
              signal={k?.sharpe}
              size="sm"
              sub={k && k.sharpe < 0 ? "LOW" : ""}
            />
            <StatBlock
              label="MAX DRAWDOWN"
              value={k ? fmtMoney(-Math.abs(k.max_drawdown_pct)) : "—"}
              tone="neg"
              size="sm"
              sub={k ? `${fmtPct(-Math.abs(k.max_drawdown_pct / 100), 2)}` : ""}
            />
            <StatBlock
              label="TOTAL TRADES"
              value={k ? fmtCount(k.trades) : "—"}
              size="sm"
              sub="0 today (0 open)"
            />
            <StatBlock
              label={isDemo ? "VIRTUAL UNREALIZED P/L" : "UNREALIZED P/L"}
              value={fmtMoney(unrealized)}
              signal={unrealized}
              size="sm"
              sub="No open positions"
            />
            <StatBlock
              label={isDemo ? "VIRTUAL REALIZED P/L" : "REALIZED P/L"}
              value={fmtMoney(realized)}
              signal={realized}
              size="sm"
              sub={k ? `Avg ${fmtMoney(k.trades ? realized / k.trades : 0)}/trade` : ""}
            />
            <StatBlock
              label={isDemo ? "VIRTUAL COMBINED P/L" : "COMBINED P/L"}
              value={fmtMoney(combined)}
              signal={combined}
              size="sm"
              sub="Realized + Unrealized"
            />
          </div>
        </Panel>

        {/* CENTER — equity chart on top, trade log below */}
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: "var(--sp-3)",
            minHeight: 0,
          }}
        >
          <Panel
            title="EQUITY CURVE"
            meta={<Pill variant="ok" dot>LIVE</Pill>}
          >
            <div style={{ height: 200 }}>
              {equity.data && equity.data.length > 0 ? (
                <EquityCurveLightweight
                  height={200}
                  series={[
                    {
                      name: "Bot P&L",
                      color: "var(--cyan)",
                      data: equity.data.map((d) => ({ ts: d.ts, value: d.bot })),
                    },
                    {
                      name: "SPY",
                      color: "var(--text-tertiary)",
                      data: equity.data.map((d) => ({ ts: d.ts, value: d.spy })),
                    },
                    {
                      name: "QQQ",
                      color: "var(--magenta)",
                      data: equity.data.map((d) => ({ ts: d.ts, value: d.qqq })),
                    },
                  ]}
                />
              ) : (
                <div
                  style={{
                    color: "var(--text-tertiary)",
                    fontSize: "var(--fs-xs)",
                  }}
                >
                  Loading equity curve…
                </div>
              )}
            </div>
          </Panel>

          <Panel
            title="TRADE LOG"
            meta={
              <span
                className="label"
                style={{ display: "inline-flex", gap: 8, alignItems: "center" }}
              >
                {trades.error
                  ? "backend unreachable"
                  : trades.data
                  ? `${visibleTrades.length} rows`
                  : "loading…"}
                {externalCount > 0 && (
                  <button
                    type="button"
                    onClick={toggleExternal}
                    aria-pressed={showExternal}
                    title={
                      showExternal
                        ? `Hide the ${externalCount} EXTERNAL row(s) — account activity the reconciler imported (another install or manual trades on the shared paper account), NOT this bot's decisions.`
                        : `Show ${externalCount} hidden EXTERNAL row(s) (reconciler-imported account activity).`
                    }
                    style={{
                      padding: "1px 6px",
                      fontSize: "10px",
                      letterSpacing: "0.06em",
                      background: showExternal
                        ? "var(--bg-panel-elevated)"
                        : "transparent",
                      border: "1px solid var(--border-default)",
                      color: showExternal
                        ? "var(--text-secondary)"
                        : "var(--text-tertiary)",
                      borderRadius: "var(--r-sm)",
                      cursor: "pointer",
                    }}
                  >
                    {showExternal ? "external: on" : `external: off (${externalCount})`}
                  </button>
                )}
              </span>
            }
            flush
          >
            {trades.error ? (
              <div
                role="alert"
                style={{
                  padding: "var(--sp-6)",
                  color: "var(--text-tertiary)",
                  fontSize: "var(--fs-sm)",
                  textAlign: "center",
                  lineHeight: "var(--lh-relaxed)",
                }}
              >
                <div
                  style={{
                    color: "var(--neg)",
                    letterSpacing: "0.08em",
                    textTransform: "uppercase",
                    fontSize: "var(--fs-xs)",
                    marginBottom: "var(--sp-2)",
                  }}
                >
                  Awaiting backend
                </div>
                <div>
                  <code style={{ color: "var(--text-secondary)" }}>
                    /api/trades
                  </code>{" "}
                  is unreachable. Start the backend with{" "}
                  <code style={{ color: "var(--cyan)" }}>make dev</code> or
                  check that{" "}
                  <code style={{ color: "var(--cyan)" }}>
                    ALPACA_KEY/ALPACA_SECRET
                  </code>{" "}
                  are set.
                </div>
                <button
                  type="button"
                  onClick={() => trades.refetch()}
                  style={{
                    marginTop: "var(--sp-3)",
                    padding: "var(--sp-1) var(--sp-3)",
                    background: "var(--bg-panel-elevated)",
                    border: "1px solid var(--border-default)",
                    color: "var(--text-secondary)",
                    fontSize: "var(--fs-xs)",
                    letterSpacing: "0.06em",
                    borderRadius: "var(--r-sm)",
                  }}
                >
                  RETRY
                </button>
              </div>
            ) : (
              <TradeLogTable
                trades={visibleTrades}
                isLoading={trades.isLoading}
                height={520}
              />
            )}
          </Panel>
        </div>

        {/* RIGHT — tabs over OPTIMIZATION / LAB / TRAINING */}
        <Panel flush>
          <div
            style={{
              padding: "var(--sp-2) var(--sp-3) 0",
              borderBottom: "1px solid var(--border-subtle)",
            }}
          >
            <Tabs<RailTab>
              ariaLabel="Right rail content"
              active={activeTab}
              onChange={setActiveTab}
              items={[
                { key: "OPTIMIZATION", label: "OPTIMIZATION" },
                { key: "LAB", label: "ALGORITHM LAB" },
                { key: "TRAINING", label: "TRAINING & FEEDBACK" },
              ]}
            />
          </div>
          <div
            style={{
              padding: "var(--sp-3)",
              minHeight: 480,
            }}
          >
            {activeTab === "OPTIMIZATION" && <OptimizationPanel chromeless />}
            {activeTab === "LAB" && <AlgorithmLabPanel chromeless />}
            {activeTab === "TRAINING" && <TrainingFeedbackPanel chromeless />}
          </div>
        </Panel>
      </div>
    </div>
  );
}

function PaperBanner() {
  return (
    <div
      role="status"
      aria-label="Paper trading mode"
      style={{
        background: "rgba(255, 191, 0, 0.08)",
        border: "1px solid var(--amber)",
        color: "var(--amber)",
        padding: "var(--sp-1) var(--sp-3)",
        fontSize: "var(--fs-xs)",
        letterSpacing: "0.12em",
        textTransform: "uppercase",
        textAlign: "center",
        fontWeight: 700,
        borderRadius: "var(--r-sm)",
      }}
    >
      PAPER TRADING MODE — NOT REAL MONEY
    </div>
  );
}

function DateChipRow({
  active,
  onChange,
}: {
  active: KpiWindow;
  onChange: (w: KpiWindow) => void;
}) {
  return (
    <div
      style={{
        display: "flex",
        gap: "var(--sp-2)",
        alignItems: "center",
        padding: "0 var(--sp-1)",
      }}
    >
      {WINDOW_OPTIONS.map((w) => (
        <button
          key={w.key}
          type="button"
          onClick={() => onChange(w.key)}
          aria-pressed={active === w.key}
          style={{
            padding: "3px 10px",
            background:
              active === w.key
                ? "var(--bg-panel-elevated)"
                : "transparent",
            color:
              active === w.key
                ? "var(--text-primary)"
                : "var(--text-tertiary)",
            border: `1px solid ${
              active === w.key ? "var(--cyan)" : "var(--border-subtle)"
            }`,
            borderRadius: "var(--r-sm)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.06em",
            fontWeight: 600,
            fontFamily: "var(--font-mono)",
            cursor: "pointer",
          }}
        >
          {w.label}
        </button>
      ))}
    </div>
  );
}
