/**
 * P.98 C — the WHAT'S RUNNING roster surfaces each strategy's holding
 * horizon: what it was DESIGNED with vs what the platform APPLIES.
 *
 * The inline chip shows the applied horizon (amber + "(capped)" when the
 * platform ceiling shortened the design); the tooltip carries the pair.
 * A strategy whose design isn't discoverable shows NOTHING here — an
 * unknown horizon must never render as a number.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import { StrategySummaryRow } from "./StrategySummaryRow";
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
        // Design honored — 30-day horizon under the 35-day ceiling.
        mkStrategy({
          id: "QUALITY_LARGECAP_TILT",
          registered_hold_days: 30,
          applied_hold_cap_days: 30,
          hold_truncated: false,
        }),
        // Design truncated by the platform cap.
        mkStrategy({
          id: "CROSS_ASSET_DUAL_MOM",
          registered_hold_days: 35,
          applied_hold_cap_days: 7,
          hold_truncated: true,
        }),
        // Design not discoverable — nothing rendered.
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
  usePromotionVerdict: () => ({ data: undefined, isLoading: false, error: null }),
}));

function renderRow() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <StrategySummaryRow />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("StrategySummaryRow · P.98 C hold horizon", () => {
  it("shows the applied horizon with the designed→applied pair in the tooltip", () => {
    renderRow();
    const chip = screen.getByTestId("hold-horizon-QUALITY_LARGECAP_TILT");
    expect(chip.textContent).toBe("hold 30d");
    expect(chip.getAttribute("title")).toContain("designed 30d → applied 30d");
    expect(chip.getAttribute("title")).toContain("designed horizon");
  });

  it("marks a truncated horizon (capped) and names both halves", () => {
    renderRow();
    const chip = screen.getByTestId("hold-horizon-CROSS_ASSET_DUAL_MOM");
    expect(chip.textContent).toBe("hold 7d (capped)");
    expect(chip.getAttribute("title")).toContain("designed 35d → applied 7d");
    expect(chip.getAttribute("title")).toMatch(/platform hold cap is shorter/);
  });

  it("renders nothing when the design is not discoverable", () => {
    renderRow();
    expect(screen.queryByTestId("hold-horizon-RSI2_REVERSION")).toBeNull();
  });
});
