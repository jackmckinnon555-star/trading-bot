/**
 * InstrumentDashboard (P.94) — the whole dashboard, drawn as instruments.
 *
 * Layout is the aviation Basic T (14 CFR 25.1321): the one thing you fly
 * by sits dead centre, the tapes flank it, and the direction-of-travel
 * band sits below. Broker/system health is an annunciator strip rather
 * than a panel competing with the trading data.
 *
 * CONTENT PARITY IS THE CONTRACT. Every `data-section-id` the classic
 * dashboard renders is rendered here too, so nothing is reachable in one
 * shell and unreachable in the other:
 *
 *   - Ten headline surfaces get true instrument representation (core P&L,
 *     risk arc, PDT slots, equity tape, session track, position axis,
 *     breaker board, annunciations, mode bar, annunciator strip), each
 *     with its list/table twin one click away.
 *   - The long tail (attribution, learning, correlation, performance,
 *     baseline, symbols, news, ROI, reports, thinking) keeps its existing
 *     dense content inside the instrument frame and the world palette.
 *     A correlation matrix does not become a dial — a matrix is already a
 *     legitimate instrument form, and inventing a gauge for it would cost
 *     information rather than add it.
 */
import { useViewMode } from "../lib/hooks/useViewMode";
import { useDashboardWiring } from "../lib/hooks/useDashboardWiring";
import { advancedSectionCount } from "../lib/sections";

import { AnnunciatorStrip, ModeBar } from "./panels/AnnunciatorStrip";
import { Annunciations } from "./panels/Annunciations";
import { BreakerBoard } from "./panels/BreakerBoard";
import { CoreInstrument } from "./panels/CoreInstrument";
import { EquityTape } from "./panels/EquityTape";
import { PdtSlots } from "./panels/PdtSlots";
import { PositionsAxis } from "./panels/PositionsAxis";
import { RiskArc } from "./panels/RiskArc";
import { SessionTrack } from "./panels/SessionTrack";

// The long tail — reused verbatim, re-themed by the world tokens.
import { BreakerBanner } from "../components/dashboard/BreakerBanner";
import { DrawdownBanner } from "../components/dashboard/DrawdownBanner";
import { WhyIdlePanel } from "../components/dashboard/WhyIdlePanel";
import { DemoLiveStatus } from "../components/dashboard/DemoLiveStatus";
import { DemoReminderBanner } from "../components/dashboard/DemoReminderBanner";
import { QuickRundown } from "../components/dashboard/QuickRundown";
import { DailySummaryCard } from "../components/dashboard/DailySummaryCard";
import { PendingReviewPanel } from "../components/domain/PendingReviewPanel";
import { SessionChecklistCard } from "../components/dashboard/SessionChecklistCard";
import { PortfolioStressPanel } from "../components/dashboard/PortfolioStressPanel";
import { JournalReviewPanel } from "../components/dashboard/JournalReviewPanel";
import { TodayTrades } from "../components/dashboard/TodayTrades";
import { EquityChart } from "../components/dashboard/EquityChart";
import { PnlBySymbol } from "../components/dashboard/PnlBySymbol";
import { ReportsCard } from "../components/dashboard/ReportsCard";
import { BotThinking } from "../components/dashboard/BotThinking";
import { SymbolChartGrid } from "../components/dashboard/SymbolChartGrid";
import { NewsEventFeed } from "../components/dashboard/NewsEventFeed";
import { ROIForecast } from "../components/dashboard/ROIForecast";
import { BaselineSummaryCard } from "../components/dashboard/BaselineSummaryCard";
import { LearningCard } from "../components/dashboard/LearningCard";
import { PnlAttribution } from "../components/dashboard/PnlAttribution";
import { TierAttributionCard } from "../components/dashboard/TierAttributionCard";
import { PerformanceStats } from "../components/dashboard/PerformanceStats";
import { StrategyCorrelationMatrix } from "../components/dashboard/StrategyCorrelationMatrix";
import { TradeChartModal } from "../components/dashboard/TradeChartModal";
import { SectionTOC } from "../components/dashboard/SectionTOC";

import "./instrument.css";

export default function InstrumentDashboard() {
  const [viewMode, setViewMode] = useViewMode();
  const advanced = viewMode === "advanced";
  const { selectedTrade, setSelectedTrade, onSelectContributor } =
    useDashboardWiring();

  return (
    <div className="ins-cluster">
      {/* Conditional banners keep their own self-gating. */}
      <BreakerBanner />
      <DrawdownBanner />
      <WhyIdlePanel />
      <DemoLiveStatus />
      <DemoReminderBanner />

      <AnnunciatorStrip />
      <ModeBar />

      {/* ── the Basic T ───────────────────────────────────────────── */}
      <div className="ins-t">
        <div className="ins-t-left">
          <RiskArc />
          <PdtSlots />
        </div>
        <div className="ins-t-centre">
          <CoreInstrument />
        </div>
        <div className="ins-t-right">
          <EquityTape />
        </div>
      </div>

      <SessionTrack />

      <div className="ins-bottom">
        <PositionsAxis />
        <BreakerBoard />
        <Annunciations />
      </div>

      {/* ── everything the classic shell shows, kept reachable ────── */}
      <div className="ins-rest">
        {/* P.101 B3 — trade approvals, only when something is waiting. */}
        <PendingReviewPanel hideWhenEmpty />
        <div data-section-id="session-brief">
          <SessionChecklistCard />
        </div>
        <div data-section-id="rundown">
          <QuickRundown />
        </div>
        <div data-section-id="today-summary">
          <DailySummaryCard />
        </div>
        <div data-section-id="trades">
          <TodayTrades onSelectTrade={setSelectedTrade} />
        </div>
        <div
          data-section-id="equity"
          style={{
            display: "grid",
            gridTemplateColumns: "2fr 1fr",
            gap: "var(--sp-3)",
          }}
          data-stack="auto"
        >
          <EquityChart />
          <PnlBySymbol />
        </div>
        <div data-section-id="reports">
          <ReportsCard />
        </div>

        {advanced ? (
          <>
            <div data-section-id="thinking">
              <BotThinking />
            </div>
            <div data-section-id="symbols">
              <SymbolChartGrid />
            </div>
            <div data-section-id="news">
              <NewsEventFeed />
            </div>
            <div data-section-id="roi">
              <ROIForecast />
            </div>
            <div data-section-id="baseline">
              <BaselineSummaryCard />
            </div>
            <div data-section-id="learning">
              <LearningCard />
            </div>
            <div
              data-section-id="attribution"
              style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}
            >
              <PnlAttribution
                onSelectContributor={onSelectContributor}
                onSelectTrade={setSelectedTrade}
              />
              <TierAttributionCard />
            </div>
            <div data-section-id="performance">
              <PerformanceStats />
            </div>
            <div data-section-id="correlation">
              <StrategyCorrelationMatrix />
            </div>
            <div data-section-id="portfolio-stress">
              <PortfolioStressPanel />
            </div>
            <div data-section-id="journal-review">
              <JournalReviewPanel />
            </div>
          </>
        ) : (
          <button
            type="button"
            data-testid="show-advanced-panels"
            onClick={() => setViewMode("advanced")}
            style={{
              border: "1px dashed var(--border-default)",
              background: "transparent",
              color: "var(--text-secondary)",
              borderRadius: "var(--r-md)",
              padding: "var(--sp-3)",
              cursor: "pointer",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-sm)",
            }}
          >
            Show {advancedSectionCount()} advanced panels (attribution,
            learning, correlation, statistics…)
          </button>
        )}

        <div className="ins-note">
          Instrument view. Every panel from the classic dashboard is here —
          the headline surfaces are drawn as instruments, and each keeps its
          list or table one click away via the ⇆ buttons. Conviction labels
          come from the paper-consistency gate, never an edge claim;{" "}
          <b>n</b> is shown beside every statistic and a sample too small to
          grade is marked as such rather than scored.
        </div>
      </div>

      <SectionTOC />

      <TradeChartModal
        open={selectedTrade !== null}
        onClose={() => setSelectedTrade(null)}
        trade={selectedTrade}
      />
    </div>
  );
}
