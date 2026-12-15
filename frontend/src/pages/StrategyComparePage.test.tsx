/**
 * StrategyComparePage smoke test (P.41.F F4).
 *
 * Coverage:
 *   1. Empty selection → "pick two strategies" hint renders.
 *   2. ?a=X&b=Y → both panels render side-by-side with stat rows.
 *   3. One side has no_data → friendly NoDataNote shows.
 *   4. Window chips render (TODAY / 1W / 1M / ALL).
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { Suspense } from "react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import StrategyComparePage from "./StrategyComparePage";

let originalFetch: typeof fetch;

function withClient(node: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0, staleTime: 0 } },
  });
  return <QueryClientProvider client={qc}>{node}</QueryClientProvider>;
}

function renderAt(path: string) {
  const router = createMemoryRouter(
    [
      {
        path: "/strategies/compare",
        element: (
          <Suspense fallback="loading…">
            <StrategyComparePage />
          </Suspense>
        ),
      },
      { path: "/", element: <div data-testid="dashboard">DASHBOARD</div> },
    ],
    { initialEntries: [path] },
  );
  return render(withClient(<RouterProvider router={router} />));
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

const STRATEGIES_PAYLOAD = {
  strategies: [
    { id: "MOMENTUM_V2", enabled: true },
    { id: "CALENDAR_SEASONALITY", enabled: true },
  ],
};

const STATS_OK_A = {
  status: "ok",
  n_trades: 47,
  sharpe_observed: 0.72,
  sharpe_ci_low: 0.41,
  sharpe_ci_high: 1.03,
  psr: 0.93,
  capm_alpha: 0.0012,
  capm_alpha_p: 0.04,
  capm_beta: 0.31,
};

const STATS_OK_B = {
  status: "ok",
  n_trades: 31,
  sharpe_observed: 0.41,
  sharpe_ci_low: 0.12,
  sharpe_ci_high: 0.70,
  psr: 0.81,
  capm_alpha: 0.0006,
  capm_alpha_p: 0.18,
  capm_beta: 0.55,
};

beforeEach(() => {
  originalFetch = global.fetch;
});

afterEach(() => {
  global.fetch = originalFetch;
});

describe("StrategyComparePage", () => {
  it("renders empty-selection hint when neither a nor b is provided", async () => {
    mockFetch((url) => {
      if (url.includes("/api/strategies")) return STRATEGIES_PAYLOAD;
      return {};
    });
    renderAt("/strategies/compare");
    expect(
      await screen.findByText(/pick two strategies to compare/i),
    ).toBeTruthy();
  });

  it("renders both panels side-by-side when ?a=X&b=Y is set", async () => {
    mockFetch((url) => {
      if (url.includes("/api/strategies")) return STRATEGIES_PAYLOAD;
      if (url.includes("/api/analytics/stats")) {
        if (url.includes("strategy=MOMENTUM_V2")) return STATS_OK_A;
        if (url.includes("strategy=CALENDAR_SEASONALITY")) return STATS_OK_B;
      }
      return {};
    });
    renderAt(
      "/strategies/compare?a=MOMENTUM_V2&b=CALENDAR_SEASONALITY&window=all",
    );
    await waitFor(() =>
      expect(screen.getAllByText(/SHARPE\b/).length).toBeGreaterThan(0),
    );
    expect(screen.getByText("PSR")).toBeTruthy();
    // P.101 C9 — the label now carries its units.
    expect(screen.getByText("CAPM α ($/day)")).toBeTruthy();
    // Both numeric values should be visible (0.72 is unique; 0.41
    // appears in B's Sharpe and A's Sharpe-CI-low so use getAllByText).
    await waitFor(() => expect(screen.getByText("0.72")).toBeTruthy());
    expect(screen.getAllByText("0.41").length).toBeGreaterThan(0);
  });

  it("falls back to '—' when one side returns no_data", async () => {
    mockFetch((url) => {
      if (url.includes("/api/strategies")) return STRATEGIES_PAYLOAD;
      if (url.includes("/api/analytics/stats")) {
        if (url.includes("strategy=MOMENTUM_V2")) return STATS_OK_A;
        if (url.includes("strategy=CALENDAR_SEASONALITY"))
          return { status: "no_data", hint: "no closed trades yet" };
      }
      return {};
    });
    renderAt(
      "/strategies/compare?a=MOMENTUM_V2&b=CALENDAR_SEASONALITY&window=all",
    );
    await waitFor(() =>
      expect(screen.getByText(/no closed trades in this window/i)).toBeTruthy(),
    );
    // The known side still shows its numeric value.
    expect(await screen.findByText("0.72")).toBeTruthy();
    // The dash fallback appears in the missing rows.
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
  });

  it("renders all 4 window chips (TODAY / 1W / 1M / ALL)", async () => {
    mockFetch((url) => {
      if (url.includes("/api/strategies")) return STRATEGIES_PAYLOAD;
      return {};
    });
    renderAt("/strategies/compare");
    expect(await screen.findByText("today")).toBeTruthy();
    expect(screen.getByText("1w")).toBeTruthy();
    expect(screen.getByText("1m")).toBeTruthy();
    expect(screen.getByText("all")).toBeTruthy();
  });
});
