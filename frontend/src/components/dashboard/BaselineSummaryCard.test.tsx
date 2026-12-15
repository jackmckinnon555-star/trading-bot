/**
 * BaselineSummaryCard smoke (P.41.H.D).
 *
 * Coverage:
 *   1. Subsystem off → "OFF" pill + empty-copy with link.
 *   2. Subsystem on → per-strategy rows render with $ amounts.
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { BaselineSummaryCard } from "./BaselineSummaryCard";

let originalFetch: typeof fetch;

function withProviders(node: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0, staleTime: 0 } },
  });
  return (
    <MemoryRouter>
      <QueryClientProvider client={qc}>{node}</QueryClientProvider>
    </MemoryRouter>
  );
}

function mockFetch(handler: (url: string) => unknown) {
  global.fetch = vi.fn((input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    const body = handler(url);
    return Promise.resolve(
      new Response(JSON.stringify(body ?? {}), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
  }) as unknown as typeof fetch;
}

beforeEach(() => {
  originalFetch = global.fetch;
});
afterEach(() => {
  global.fetch = originalFetch;
  vi.clearAllMocks();
});

describe("BaselineSummaryCard", () => {
  it("renders the OFF state when subsystem disabled", async () => {
    mockFetch(() => ({
      enabled: false,
      reason: "off",
      books: [],
      tick_count: 0,
    }));
    render(withProviders(<BaselineSummaryCard />));
    await waitFor(() => {
      expect(
        screen.getByText(/Parallel subsystem off/i),
      ).toBeInTheDocument();
    });
    expect(screen.getAllByText(/OFF/i).length).toBeGreaterThan(0);
  });

  it("renders per-strategy rows when subsystem enabled", async () => {
    mockFetch(() => ({
      enabled: true,
      tick_count: 142,
      paused_books: [],
      tracked_orders: 1,
      books: [
        {
          id: 1,
          tenant_id: "default",
          strategy_id: "MOMENTUM_V2",
          starting_equity: 10_000,
          current_equity: 10_042.3,
          pnl: 42.3,
          opened_at: "2026-05-13T00:00:00",
        },
        {
          id: 2,
          tenant_id: "default",
          strategy_id: "CALENDAR_SEASONALITY",
          starting_equity: 10_000,
          current_equity: 9_972.4,
          pnl: -27.6,
          opened_at: "2026-05-13T00:00:00",
        },
      ],
    }));
    render(withProviders(<BaselineSummaryCard />));
    await waitFor(() => {
      expect(screen.getByText(/MOMENTUM_V2/)).toBeInTheDocument();
    });
    expect(screen.getByText(/CALENDAR_SEASONALITY/)).toBeInTheDocument();
    expect(screen.getByText(/View weekly report/)).toBeInTheDocument();
    expect(screen.getByText(/PARALLEL · 142 ticks/i)).toBeInTheDocument();
  });
});
