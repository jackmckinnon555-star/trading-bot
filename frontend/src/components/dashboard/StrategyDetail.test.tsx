/**
 * StrategyDetail un-cataloged fallback (P.60 readiness).
 *
 * 8 of the 13 live strategies (the newer daily diversifiers + ORB/SMALL_CAP)
 * have no STRATEGY_CATALOG entry. Previously clicking one rendered the
 * misleading "No strategy selected." This pins the honest fallback: an
 * "under observation" note for an un-cataloged strategy, and "No strategy
 * selected" ONLY when nothing is selected.
 */
import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";

import { StrategyDetail } from "./StrategyDetail";

describe("StrategyDetail un-cataloged fallback", () => {
  it("shows an honest 'under observation' note for a strategy with no catalog entry", () => {
    render(
      <StrategyDetail open onClose={() => {}} strategyId="RSI2_REVERSION" />,
    );
    expect(screen.getByTestId("strategy-detail-undocumented")).toBeTruthy();
    // The misleading "nothing selected" message must NOT appear.
    expect(screen.queryByText("No strategy selected.")).toBeNull();
    // p41.9.4 — the apostrophes must render literally as ' (not "&apos;").
    expect(screen.getByText(/a strategy hasn't earned/i)).toBeTruthy();
  });

  it("shows 'No strategy selected' only when strategyId is null", () => {
    render(<StrategyDetail open onClose={() => {}} strategyId={null} />);
    expect(screen.getByText("No strategy selected.")).toBeTruthy();
    expect(screen.queryByTestId("strategy-detail-undocumented")).toBeNull();
  });

  it("renders the citation body (no fallback) for a cataloged strategy", () => {
    render(<StrategyDetail open onClose={() => {}} strategyId="MOMENTUM_V2" />);
    expect(screen.queryByTestId("strategy-detail-undocumented")).toBeNull();
    expect(screen.queryByText("No strategy selected.")).toBeNull();
  });
});
