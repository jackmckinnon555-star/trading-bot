/**
 * P.78.A5 — AnalyticsPage honesty tests. The six chart panels used to
 * render synthetic fixtures; they now render only real hook data.
 *
 * Hooks are mocked at the module level (same pattern as
 * PnlHeader.test.tsx) so no QueryClient / fetch layer is needed. The
 * equity-curve mock stays empty in every test so the lightweight-charts
 * canvas component never mounts under jsdom.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, within } from "@testing-library/react";
import type { Trade } from "../types/api";

let tradesData: Trade[] | undefined;

vi.mock("../lib/hooks/useKpis", () => ({
  useKpis: () => ({ data: undefined, isLoading: false }),
}));
vi.mock("../lib/hooks/useTrades", () => ({
  useTrades: () => ({ data: tradesData, isLoading: false }),
}));
vi.mock("../lib/hooks/useEquityCurve", () => ({
  useEquityCurve: () => ({ data: [], isLoading: false }),
}));

import AnalyticsPage from "./AnalyticsPage";

function trade(overrides: Partial<Trade>): Trade {
  return {
    id: 1,
    symbol: "AAPL",
    side: "BUY",
    entry_time: "2026-07-01T14:00:00",
    entry_price: 100,
    exit_time: "2026-07-01T14:30:00",
    exit_price: 101,
    qty: 10,
    pnl: 10,
    pnl_pct: 1,
    reason: "TARGET_HIT",
    signal_score: null,
    signal_tags: null,
    regime: null,
    price_tier: null,
    atr_stop_mult: null,
    atr_target_mult: null,
    max_hold_seconds: null,
    stop_price: null,
    target_price: null,
    slippage_bps: null,
    status: "CLOSED",
    ...overrides,
  };
}

beforeEach(() => {
  tradesData = [];
});

describe("AnalyticsPage", () => {
  it("shows an honest empty state on every panel when there is no data", () => {
    const { container } = render(<AnalyticsPage />);
    // 5 trade panels + the equity panel = 6 empty states, zero sample data.
    expect(
      screen.getAllByText("No closed trades in this window yet."),
    ).toHaveLength(6);
    // The old fabricated fixtures are gone: no synthetic tag names, no
    // fabricated regime bars.
    expect(container.textContent).not.toContain("SP500 Bonus");
    expect(container.textContent).not.toContain("Backtest import");
    expect(container.textContent).not.toContain("reconciled from Alpaca");
    expect(container.textContent).not.toContain("BACKTEST");
  });

  it("labels the trade panels as including baseline trades", () => {
    render(<AnalyticsPage />);
    expect(
      screen.getByText("P&L DISTRIBUTION (incl. baseline)"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("SIGNAL PERFORMANCE (incl. baseline)"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("DURATION VS P&L (incl. baseline)"),
    ).toBeInTheDocument();
    expect(screen.getByText("REGIME (incl. baseline)")).toBeInTheDocument();
    expect(screen.getByText("HOURLY (incl. baseline)")).toBeInTheDocument();
  });

  it("renders the distribution + regime panels from real trades", () => {
    tradesData = [
      trade({ id: 1, pnl: 50, regime: "CHOPPY", signal_tags: ["strat:ORB_BREAKOUT"] }),
      trade({ id: 2, pnl: -20, regime: null, signal_tags: ["High Vol"] }),
    ];
    render(<AnalyticsPage />);
    // The trade-fed panels leave their empty states behind…
    for (const id of [
      "analytics-pnl-distribution",
      "analytics-signal-performance",
      "analytics-duration",
      "analytics-regime",
      "analytics-hourly",
    ]) {
      expect(
        within(screen.getByTestId(id)).queryByTestId("empty-hint"),
      ).toBeNull();
    }
    // …while the equity panel (mocked to an empty curve) stays honest.
    expect(
      within(screen.getByTestId("analytics-equity")).getByTestId("empty-hint"),
    ).toBeInTheDocument();
  });
});
