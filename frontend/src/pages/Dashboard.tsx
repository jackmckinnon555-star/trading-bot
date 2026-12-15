/**
 * Dashboard — single-page operator screen (P.19 + P.20 charts).
 *
 * Layout:
 *   Row 1:  StatusCard (320px)  ·  DecisionFeed (1fr)
 *   Row 2:  EquityChart (2fr)   ·  PnlBySymbol (1fr)
 *   Row 3:  SymbolChartGrid (full — auto-fits per symbol)
 *   Row 4:  OpenPositions  (clickable rows → TradeChartModal)
 *   Row 5:  TodayTrades    (clickable rows → TradeChartModal)
 *
 * In DEMO mode a small disclosure note explains that the real-time
 * built-in data feed + virtual fills are illustrative — real edge
 * requires enabling cited strategies (see Strategy Lab drawer).
 */
import { Suspense, lazy, useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { subscribeFrames } from "../lib/ws";
import { StatusCard } from "../components/dashboard/StatusCard";
import { DecisionFeed } from "../components/dashboard/DecisionFeed";
import { PendingReviewPanel } from "../components/domain/PendingReviewPanel";
import { SessionChecklistCard } from "../components/dashboard/SessionChecklistCard";
import { PortfolioStressPanel } from "../components/dashboard/PortfolioStressPanel";
import { JournalReviewPanel } from "../components/dashboard/JournalReviewPanel";
import { EquityChart } from "../components/dashboard/EquityChart";
import { PnlBySymbol } from "../components/dashboard/PnlBySymbol";
import { SymbolChartGrid } from "../components/dashboard/SymbolChartGrid";
import { OpenPositions } from "../components/dashboard/OpenPositions";
import { TodayTrades } from "../components/dashboard/TodayTrades";
import { TradeChartModal } from "../components/dashboard/TradeChartModal";
import { StrategySummaryRow } from "../components/dashboard/StrategySummaryRow";
import { ROIForecast } from "../components/dashboard/ROIForecast";
import { WelcomeCard } from "../components/dashboard/WelcomeCard";
import { PerformanceStats } from "../components/dashboard/PerformanceStats";
import { StrategyCorrelationMatrix } from "../components/dashboard/StrategyCorrelationMatrix";
import { BreakerBanner } from "../components/dashboard/BreakerBanner";
import { DemoReminderBanner } from "../components/dashboard/DemoReminderBanner";
import { DemoLiveStatus } from "../components/dashboard/DemoLiveStatus";
import { BotThinking } from "../components/dashboard/BotThinking";
import { DrawdownBanner } from "../components/dashboard/DrawdownBanner";
import { WhyIdlePanel } from "../components/dashboard/WhyIdlePanel";
import { DailySummaryCard } from "../components/dashboard/DailySummaryCard";
import { PnlAttribution } from "../components/dashboard/PnlAttribution";
import { LearningCard } from "../components/dashboard/LearningCard";
import { TierAttributionCard } from "../components/dashboard/TierAttributionCard";
import { BaselineSummaryCard } from "../components/dashboard/BaselineSummaryCard";
import { ReportsCard } from "../components/dashboard/ReportsCard";
import { QuickRundown } from "../components/dashboard/QuickRundown";
import { NewsEventFeed } from "../components/dashboard/NewsEventFeed";
import { HeroCard } from "../components/dashboard/HeroCard";
import { FirstRunTour } from "../components/chrome/FirstRunTour";
import { SectionTOC } from "../components/dashboard/SectionTOC";
import { useViewMode } from "../lib/hooks/useViewMode";
import { useAppearance } from "../lib/hooks/useAppearance";
import { advancedSectionCount } from "../lib/sections";
import { api } from "../lib/api";
import type { Trade } from "../types/api";

// P.94 — the instrument shell is lazy so operators on the classic default
// (which is everyone until they opt in) never download it.
const InstrumentDashboard = lazy(() => import("../instrument/InstrumentDashboard"));

export default function Dashboard() {
  // P.94 — appearance fork. Classic is the default and is completely
  // untouched by the instrument work; the world palettes are scoped to
  // `[data-world]`, which is only ever set while the instrument shell is
  // active. The `key` forces a remount on a world change because
  // chartTheme() resolves CSS variables imperatively at call time and
  // hands concrete colour strings to the chart libraries — without a
  // remount the charts would keep the previous world's palette.
  const appearance = useAppearance();
  if (appearance.instrument) {
    return (
      <Suspense fallback={null}>
        <div key={appearance.world} style={{ display: "contents" }}>
          <InstrumentDashboard />
        </div>
      </Suspense>
    );
  }
  return <ClassicDashboard />;
}

function ClassicDashboard() {
  const [latestTs, setLatestTs] = useState<string | null>(null);
  const [activeStrategy, setActiveStrategy] = useState<string | null>(null);
  const [selectedTrade, setSelectedTrade] = useState<Trade | null>(null);
  // P.77.C2 — Simple/Advanced view split. Simple (the default) shows the
  // money-first core; Advanced adds the statistics/internals panels.
  const [viewMode, setViewMode] = useViewMode();
  const advanced = viewMode === "advanced";

  // P.22.E2 — WebSocket-driven cache invalidation. The TRADES topic
  // fires on every fill/close so we can update the dashboard within
  // ~100ms of broker confirmation instead of waiting up to 4s for the
  // next polling tick.
  const qc = useQueryClient();
  // P.36 — let any descendant open the trade modal by dispatching a
  // CustomEvent. QuickRundown's candle tiles use this to deep-link to
  // the most-recent trade for the symbol.
  useEffect(() => {
    function onOpenTrade(e: Event) {
      const t = (e as CustomEvent<Trade>).detail;
      if (t && typeof t === "object") {
        setSelectedTrade(t);
      }
    }
    window.addEventListener("tra:open-trade-modal", onOpenTrade);
    return () => window.removeEventListener("tra:open-trade-modal", onOpenTrade);
  }, []);

  // No per-topic seq dedupe: the backend never replays frames, and its
  // counters restart at 1 after a restart, so "seq <= last seen" only ever
  // dropped new frames (a repeated invalidation is harmless anyway).
  useEffect(() => {
    const off = subscribeFrames((frame) => {
      // P.31 F10 — extended dispatch covers all topics published by
      // the backend so dashboard cards refresh within ~100ms of the
      // server-side event instead of waiting for the next polling
      // tick (3-30s depending on the hook).
      if (frame.topic === "TRADES") {
        qc.invalidateQueries({ queryKey: ["trades"] });
        qc.invalidateQueries({ queryKey: ["active-symbols"] });
        // P.25 — attribution picks up the new closed-trade aggregates.
        qc.invalidateQueries({ queryKey: ["analytics", "attribution"] });
        // P.26 — learning state reflects fresh per-factor IC after close.
        qc.invalidateQueries({ queryKey: ["learning"] });
      } else if (frame.topic === "KPI") {
        qc.invalidateQueries({ queryKey: ["kpis"] });
      } else if (frame.topic === "EQUITY") {
        qc.invalidateQueries({ queryKey: ["kpis"] });
        qc.invalidateQueries({ queryKey: ["equity"] });
      } else if (frame.topic === "REGIME") {
        qc.invalidateQueries({ queryKey: ["analytics", "stats"] });
      } else if (frame.topic === "POSITIONS") {
        qc.invalidateQueries({ queryKey: ["trades"] });
      } else if (frame.topic === "OPTIMIZER") {
        qc.invalidateQueries({ queryKey: ["optimizer"] });
      } else if (frame.topic === "EVOLUTION") {
        qc.invalidateQueries({ queryKey: ["algo-lab"] });
      } else if (frame.topic === "HEATMAP") {
        qc.invalidateQueries({ queryKey: ["sectors"] });
      } else if (frame.topic === "OVERRIDES") {
        qc.invalidateQueries({ queryKey: ["training"] });
      } else if (frame.topic === "SIMULATOR") {
        qc.invalidateQueries({ queryKey: ["simulator"] });
      } else if (frame.topic === "COUNTERFACTUAL") {
        qc.invalidateQueries({ queryKey: ["counterfactual"] });
        qc.invalidateQueries({ queryKey: ["learning"] });
      } else if (frame.topic === "LIFECYCLE") {
        qc.invalidateQueries({ queryKey: ["learning"] });
        qc.invalidateQueries({ queryKey: ["strategies"] });
      } else if (frame.topic === "FREEZE") {
        qc.invalidateQueries({ queryKey: ["learning", "freeze-windows"] });
      }

      // Kill-switch and breaker toasts are shown app-wide by
      // useCriticalToastWiring (AppFrame).
      // SCANNER, LOGS, NEWS, HEALTH are Pattern B (mutate Zustand
      // store directly via lib/store.ts dispatch) — no invalidation
      // needed here.
    });
    return off;
  }, [qc]);

  // P.25 — when the operator clicks "→ Why" on a top-contributor row,
  // fetch the full trade by id and open the TradeChartModal. The trade
  // may not be in any local trades-list cache (e.g. it's a 1W winner
  // outside today's OpenPositions+TodayTrades fetch), so we go to the
  // single-trade endpoint directly.
  const onSelectContributor = async (id: number) => {
    try {
      const t = await api.get<Trade>(`/api/trades/${id}`);
      setSelectedTrade(t);
    } catch {
      /* swallow — endpoint may return 404 for reconciled-only trades */
    }
  };

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-3)",
        padding: "var(--sp-3)",
      }}
    >
      {/* P.33.3 layout — observe → attend → analyse → calibrate.
          Top: status + situational awareness. Middle: positions +
          activity. Bottom: deeper analysis (weekly review only). */}
      <BreakerBanner />
      <DrawdownBanner />
      {/* P.63.B — single "why isn't the bot trading?" banner; renders only
          when the health summary carries a derived idle_reason. */}
      <WhyIdlePanel />
      <DemoLiveStatus />
      <DemoReminderBanner />

      {/* — P.77.C1: the money answer, FIRST. Plain-English "am I making
          money + is the bot OK?" hero. The BotThinking stream (previously
          the first thing a new user read) moved to the Advanced view. — */}
      <section data-section-id="hero"><HeroCard /></section>

      {/* — observe — */}
      <section data-section-id="rundown"><QuickRundown /></section>
      <FirstRunTour />
      {/* P.78.C7 — LiveTitle moved to AppFrame so the app-window/taskbar
          title stays live on EVERY route (/baseline, /analytics, …), not
          just the dashboard. */}
      <WelcomeCard
        onOpenSettings={() =>
          window.dispatchEvent(
            new CustomEvent("tra:open-drawer", { detail: "settings" }),
          )
        }
      />

      {/* — engine state + decisions — */}
      <section
        data-section-id="status"
        data-stack="auto"
        style={{
          display: "grid",
          gridTemplateColumns: "320px minmax(0, 1fr)",
          gap: "var(--sp-3)",
          alignItems: "stretch",
        }}
      >
        <StatusCard
          lastActionTs={latestTs}
          activeStrategyId={activeStrategy}
        />
        <DecisionFeed
          onLatestTs={setLatestTs}
          onActiveStrategy={setActiveStrategy}
          height={420}
        />
      </section>

      {/* P.101 B3 — trade approvals. Renders only when something is waiting;
          before, the queue was reachable only from a page the router
          redirects away from, so a parked trade simply expired. */}
      <PendingReviewPanel hideWhenEmpty />

      {/* P.101 H — before-the-open checklist (health, readiness, expiring
          items, positions, earnings, regime, today's timeline). */}
      <section data-section-id="session-brief"><SessionChecklistCard /></section>

      {/* P.63.B — plain-English EOD-style read on the day, populated
          mid-session from today's closed trades. */}
      <section data-section-id="today-summary"><DailySummaryCard /></section>

      {/* — strategies — */}
      <section data-section-id="strategies"><StrategySummaryRow /></section>

      {/* — active book — */}
      <section
        data-section-id="positions"
        data-stack="auto"
        style={{
          display: "grid",
          gridTemplateColumns: "minmax(0, 1fr) minmax(0, 1fr)",
          gap: "var(--sp-3)",
          alignItems: "stretch",
        }}
      >
        <OpenPositions onSelectTrade={setSelectedTrade} />
        <TodayTrades onSelectTrade={setSelectedTrade} />
      </section>

      {/* — P&L visuals — */}
      <section
        data-section-id="equity"
        data-stack="auto"
        style={{
          display: "grid",
          gridTemplateColumns: "minmax(0, 2fr) minmax(0, 1fr)",
          gap: "var(--sp-3)",
          alignItems: "stretch",
        }}
      >
        <EquityChart />
        <PnlBySymbol />
      </section>

      {/* — P.48 auto-written report files (Desktop folder) — */}
      <section data-section-id="reports"><ReportsCard /></section>

      {/* ── ADVANCED VIEW ONLY (P.77.C2) — statistics + internals ── */}
      {advanced ? (
        <>
          {/* P.51 — live bot thought process: per-strategy current
              thinking + full gate-level decision stream. Advanced-only:
              this is raw machine reasoning, not a money answer. */}
          <section data-section-id="thinking"><BotThinking /></section>
          <section data-section-id="symbols"><SymbolChartGrid /></section>

          {/* — situational awareness — */}
          <section data-section-id="news"><NewsEventFeed /></section>

          {/* — projection — */}
          <section data-section-id="roi"><ROIForecast /></section>

          {/* — P.41.H BASELINE subsystem summary — */}
          <section data-section-id="baseline"><BaselineSummaryCard /></section>

          {/* — analyse (weekly+ review surfaces) — */}
          <section data-section-id="learning"><LearningCard /></section>
          <section data-section-id="attribution">
            <PnlAttribution
              onSelectContributor={onSelectContributor}
              onSelectTrade={setSelectedTrade}
            />
            <TierAttributionCard />
          </section>
          <section data-section-id="performance"><PerformanceStats /></section>
          <section data-section-id="correlation"><StrategyCorrelationMatrix /></section>
          {/* P.101 F + G — read-only; neither can place, size or refuse a trade. */}
          <section data-section-id="portfolio-stress"><PortfolioStressPanel /></section>
          <section data-section-id="journal-review"><JournalReviewPanel /></section>
        </>
      ) : (
        /* Simple view — nothing is hidden without a door: one click
           reveals the advanced panels (persisted). */
        <button
          type="button"
          data-testid="show-advanced-panels"
          onClick={() => setViewMode("advanced")}
          style={{
            background: "var(--bg-panel)",
            border: "1px dashed var(--border-subtle)",
            borderRadius: "var(--r-md, 8px)",
            color: "var(--text-secondary)",
            padding: "var(--sp-2) var(--sp-3)",
            cursor: "pointer",
            fontSize: "var(--fs-sm)",
          }}
        >
          Show {advancedSectionCount()} advanced panels (statistics, bot
          thinking, attribution…)
        </button>
      )}

      <HotkeyHint />

      {/* P.41.C N8 — sticky vertical TOC; CSS-gated to ≥1280px viewports. */}
      <SectionTOC />

      <TradeChartModal
        open={selectedTrade !== null}
        onClose={() => setSelectedTrade(null)}
        trade={selectedTrade}
      />
    </div>
  );
}

function HotkeyHint() {
  return (
    <div
      style={{
        textAlign: "center",
        color: "var(--text-tertiary)",
        fontSize: "11px",
        letterSpacing: "0.06em",
        padding: "var(--sp-1)",
        opacity: 0.7,
      }}
    >
      {/* P.77 — labels synced to the P.41.M Ctrl+Shift bindings (this
          footer still showed the pre-migration bare letters). */}
      <kbd style={kbdStyle}>Ctrl+Shift+K</kbd> kill ·{" "}
      <kbd style={kbdStyle}>Ctrl+Shift+P</kbd> pause ·{" "}
      <kbd style={kbdStyle}>Ctrl+Shift+S</kbd> settings ·{" "}
      <kbd style={kbdStyle}>Ctrl+Shift+H</kbd> help ·{" "}
      <kbd style={kbdStyle}>Ctrl+K</kbd> palette ·{" "}
      <kbd style={kbdStyle}>Shift+?</kbd> all shortcuts
    </div>
  );
}

const kbdStyle: React.CSSProperties = {
  display: "inline-block",
  padding: "1px 5px",
  margin: "0 1px",
  border: "1px solid var(--border-subtle)",
  borderRadius: 3,
  background: "var(--bg-panel-elevated)",
  color: "var(--text-secondary)",
  fontFamily: "var(--font-mono)",
  fontSize: "10px",
  fontWeight: 600,
};
