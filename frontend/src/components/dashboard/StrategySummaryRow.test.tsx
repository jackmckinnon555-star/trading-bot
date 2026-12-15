/**
 * P.61 / P.76 — the WHAT'S RUNNING panel surfaces a 3-way conviction status:
 * PROVEN (earned an edge, holds capital), UNLOCKED (holds paper capital but not
 * yet proven), LOCKED ($0 — not unlocked / locked out).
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
    timeframe: "INTRADAY",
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
        mkStrategy({
          id: "PAIRS_STAT_ARB",
          conviction: {
            status: "PROVEN",
            holds_capital: true,
            sample_n: 25,
            realized_expectancy: 31.7,
            realized_sharpe: 0.4,
            source: "primary",
          },
        }),
        mkStrategy({
          id: "IBS_REVERSION",
          conviction: {
            status: "UNLOCKED",
            holds_capital: true,
            sample_n: 8,
            realized_expectancy: 0.4,
            realized_sharpe: 0.05,
            source: "combined",
          },
        }),
        mkStrategy({
          id: "RSI2_REVERSION",
          conviction: {
            status: "LOCKED",
            holds_capital: false,
            sample_n: 8,
            realized_expectancy: -1.2,
            realized_sharpe: -0.1,
            source: "combined",
          },
        }),
        // P.77.B4 — a capability-blocked strategy (never registered): the
        // backend row carries only id/registered/enabled/blocked_reason.
        {
          id: "EARNINGS_SHORT_VOL",
          registered: false,
          enabled: false,
          blocked_reason: "needs Finnhub key — add in Settings",
          track_record: null,
        } as unknown as StrategySummary,
      ],
    },
    error: null,
    isLoading: false,
    refetch: () => {},
  }),
  // P.91 Batch 4 — EnableStrategyConfirm (rendered by this row) reads the
  // LIVE verdict hook; outside LIVE it is disabled and returns nothing.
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

describe("StrategySummaryRow conviction pills", () => {
  it("shows the 3-way conviction status: PROVEN / UNLOCKED / LOCKED $0", () => {
    renderRow();
    expect(screen.getByText("PROVEN")).toBeTruthy();
    expect(screen.getByText("UNLOCKED")).toBeTruthy();
    expect(screen.getByText("LOCKED $0")).toBeTruthy();
    // The generic "LIVE" fallback must NOT appear when conviction is present.
    expect(screen.queryByText("LIVE")).toBeNull();
  });

  it("shows a friendly display name for a catalog-less strategy id (P.75 B1)", () => {
    // RSI2_REVERSION has no full StrategyCitation entry; displayNameFor maps
    // it to a readable name instead of leaking the raw SCREAMING_SNAKE id.
    renderRow();
    expect(screen.getByText("RSI-2 Reversion")).toBeTruthy();
    expect(screen.queryByText("RSI2_REVERSION")).toBeNull();
  });

  it("renders a capability-blocked strategy with a BLOCKED chip + plain reason (P.77.B4)", () => {
    renderRow();
    expect(screen.getByText("BLOCKED")).toBeTruthy();
    expect(
      screen.getByText("needs Finnhub key — add in Settings"),
    ).toBeTruthy();
  });
});
