/**
 * P.98 C (K4) — the Strategy Lab shows each strategy's holding horizon as a
 * DESIGNED / APPLIED pair, read from the `/api/strategies` row
 * (`registered_hold_days` / `applied_hold_cap_days` / `hold_truncated`).
 *
 * The release promised the pair here, but the drawer never read those fields
 * (only the dashboard roster chip and OPEN POSITIONS did). The honesty pins:
 * an unknown half reads "—" (the applied cap never stands in for an unknown
 * design), CAPPED appears only when truncation is TRUE (never for null), and a
 * row with neither half known renders no hold line at all.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

import { StrategyLabDrawer } from "./StrategyLabDrawer";
import type { StrategySummary } from "../../types/strategies";

function mkStrategy(over: Partial<StrategySummary>): StrategySummary {
  return {
    id: "X",
    sleeve_pct: 0.1,
    timeframe: "MULTI_DAY",
    enabled: true,
    open_trades: 0,
    last_emit_at: null,
    error_count: 0,
    last_error: null,
    health: { id: "X", last_emit_at: null, n_emitted: 3, n_open: 0, errors_24h: 0 },
    track_record: null,
    ...over,
  };
}

vi.mock("../../lib/hooks/useStrategies", () => ({
  useStrategies: () => ({
    data: {
      status: "ok",
      strategies: [
        // Design honored.
        mkStrategy({
          id: "QUALITY_LARGECAP_TILT",
          registered_hold_days: 30,
          applied_hold_cap_days: 30,
          hold_truncated: false,
        }),
        // Design truncated by the platform ceiling.
        mkStrategy({
          id: "FIFTY_TWO_WEEK_HIGH_XS",
          registered_hold_days: 126,
          applied_hold_cap_days: 35,
          hold_truncated: true,
        }),
        // Design unknown — the applied value must not be shown as the design.
        mkStrategy({
          id: "ORB_BREAKOUT",
          timeframe: "INTRADAY",
          registered_hold_days: null,
          applied_hold_cap_days: 7,
          hold_truncated: null,
        }),
        // Nothing known — no hold line.
        mkStrategy({
          id: "RSI2_REVERSION",
          registered_hold_days: null,
          applied_hold_cap_days: null,
          hold_truncated: null,
        }),
      ],
    },
    error: null,
    isLoading: false,
    refetch: () => {},
  }),
}));
// Children with their own queries / portals — not under test here.
vi.mock("../domain/AlgorithmLabPanel", () => ({ AlgorithmLabPanel: () => null }));
vi.mock("../dashboard/EnableStrategyConfirm", () => ({
  EnableStrategyConfirm: () => null,
}));
vi.mock("../dashboard/StrategyDetail", () => ({ StrategyDetail: () => null }));
vi.mock("../../lib/api", () => ({ api: { post: vi.fn() } }));
vi.mock("../../lib/milestones", () => ({ fireMilestone: vi.fn() }));

function mount() {
  return render(<StrategyLabDrawer open onClose={() => {}} />);
}

describe("StrategyLabDrawer · P.98 C designed / applied hold (K4)", () => {
  it("shows the designed / applied pair for each strategy", () => {
    mount();
    const line = screen.getByTestId("lab-hold-QUALITY_LARGECAP_TILT");
    expect(line.textContent).toContain("designed 30d");
    expect(line.textContent).toContain("applied 30d");
    expect(line.textContent).not.toContain("CAPPED");
  });

  it("marks a truncated horizon CAPPED and names both halves", () => {
    mount();
    const line = screen.getByTestId("lab-hold-FIFTY_TWO_WEEK_HIGH_XS");
    expect(line.textContent).toContain("designed 126d");
    expect(line.textContent).toContain("applied 35d");
    expect(line.textContent).toContain("CAPPED");
  });

  it("renders an unknown design as — and never substitutes the cap for it", () => {
    mount();
    const line = screen.getByTestId("lab-hold-ORB_BREAKOUT");
    expect(line.textContent).toContain("designed —");
    expect(line.textContent).toContain("applied 7d");
    expect(line.textContent).not.toContain("CAPPED");
  });

  it("renders no hold line when neither half is known", () => {
    mount();
    expect(screen.getByText("RSI2_REVERSION")).toBeInTheDocument();
    expect(screen.queryByTestId("lab-hold-RSI2_REVERSION")).toBeNull();
  });
});
