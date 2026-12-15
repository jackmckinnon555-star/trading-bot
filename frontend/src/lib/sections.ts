/**
 * sections.ts (P.77.C2) — the single source of truth for dashboard
 * sections: id (the `data-section-id`), label (the TOC text) and tier.
 *
 * Consumed by BOTH Dashboard.tsx (which sections render in the current
 * view mode) and SectionTOC.tsx (which entries to list) — so the TOC can
 * never drift from the page again (pre-P.77 it was missing
 * `today-summary` + `baseline`, which existed on the page).
 *
 * tier:
 *   - "simple"   — part of the money-first core view (default).
 *   - "advanced" — statistics / internals; rendered only in Advanced view.
 */
export type SectionTier = "simple" | "advanced";

export interface DashboardSection {
  id: string;
  label: string;
  tier: SectionTier;
}

export const DASHBOARD_SECTIONS: DashboardSection[] = [
  { id: "hero", label: "Overview", tier: "simple" },
  { id: "rundown", label: "Quick Rundown", tier: "simple" },
  { id: "status", label: "Status + Decisions", tier: "simple" },
  // P.101 H — the pre-session checklist.
  { id: "session-brief", label: "Before the open", tier: "simple" },
  { id: "today-summary", label: "Today's Summary", tier: "simple" },
  { id: "strategies", label: "Strategies", tier: "simple" },
  { id: "positions", label: "Positions + Trades", tier: "simple" },
  { id: "equity", label: "Equity + P&L by symbol", tier: "simple" },
  { id: "reports", label: "Reports", tier: "simple" },
  { id: "thinking", label: "Bot Thinking", tier: "advanced" },
  { id: "symbols", label: "Per-symbol charts", tier: "advanced" },
  { id: "news", label: "News + events", tier: "advanced" },
  // P.98 — id kept stable (persisted TOC/section prefs key off it); the
  // panel is no longer a forecast, so only the label changed.
  { id: "roi", label: "Strategy evidence", tier: "advanced" },
  { id: "baseline", label: "Validation book", tier: "advanced" },
  { id: "learning", label: "Learning", tier: "advanced" },
  { id: "attribution", label: "Attribution", tier: "advanced" },
  { id: "performance", label: "Performance stats", tier: "advanced" },
  { id: "correlation", label: "Strategy correlation", tier: "advanced" },
  // P.101 F + G — read-only risk and journal tools.
  { id: "portfolio-stress", label: "Portfolio risk", tier: "advanced" },
  { id: "journal-review", label: "Journal review", tier: "advanced" },
];

/** Sections visible in the given mode (Advanced shows everything). */
export function visibleSections(
  mode: "simple" | "advanced",
): DashboardSection[] {
  if (mode === "advanced") return DASHBOARD_SECTIONS;
  return DASHBOARD_SECTIONS.filter((s) => s.tier === "simple");
}

/** Count of sections hidden by Simple view (drives "Show N advanced
 * panels"). */
export function advancedSectionCount(): number {
  return DASHBOARD_SECTIONS.filter((s) => s.tier === "advanced").length;
}
