/**
 * BaselineReportsPage smoke (P.41.H.D).
 *
 * Coverage:
 *   1. Off state renders OFF pill + Settings link copy.
 *   2. On state — selecting a report fetches detail + renders table.
 *   3. Generate Now button POSTs and refreshes the selection.
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Suspense } from "react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import BaselineReportsPage from "./BaselineReportsPage";

let originalFetch: typeof fetch;

function withClient(node: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0, staleTime: 0 } },
  });
  return <QueryClientProvider client={qc}>{node}</QueryClientProvider>;
}

function renderRoot() {
  const router = createMemoryRouter(
    [
      {
        path: "/baseline",
        element: (
          <Suspense fallback="loading…">
            <BaselineReportsPage />
          </Suspense>
        ),
      },
      { path: "/", element: <div>DASH</div> },
    ],
    { initialEntries: ["/baseline"] },
  );
  return render(withClient(<RouterProvider router={router} />));
}

function mockFetch(handler: (url: string, init?: RequestInit) => unknown) {
  global.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const body = handler(url, init);
    const status =
      typeof body === "object" && body !== null && "_status" in (body as any)
        ? (body as any)._status
        : 200;
    return Promise.resolve(
      new Response(JSON.stringify(body ?? {}), {
        status,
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

const REPORT_PAYLOAD = {
  enabled: true,
  id: 1,
  period_kind: "WEEKLY",
  period_label: "2026-W20",
  iso_week: "2026-W20",
  week_start: "2026-05-11",
  week_end: "2026-05-17",
  generated_at: "2026-05-17T17:00:00Z",
  narrative_md: "Strong week.",
  payload: {
    iso_week: "2026-W20",
    week_start: "2026-05-11",
    week_end: "2026-05-17",
    generated_at: "2026-05-17T17:00:00Z",
    tenant_id: "default",
    sleeve_equity_per_strategy: 10_000,
    capital_tiers: [5_000, 25_000, 100_000, 500_000],
    strategies: [
      {
        strategy_id: "MOMENTUM_V2",
        n_trades: 12,
        wins: 8,
        losses: 4,
        win_rate: 0.667,
        sleeve_equity_start: 10_000,
        sleeve_equity_end: 10_042,
        realized_pnl_sleeve: 42,
        sharpe_observed: 0.4,
        max_drawdown_pct: 0.01,
        projections: [
          {
            capital: 5_000,
            projected_pnl: 21,
            cost_drag_bps: 0,
            cost_drag_dollars: 0,
            n_trades: 12,
            notes: [],
          },
          {
            capital: 25_000,
            projected_pnl: 105,
            cost_drag_bps: 1,
            cost_drag_dollars: 0.5,
            n_trades: 12,
            notes: [],
          },
          {
            capital: 100_000,
            projected_pnl: 410,
            cost_drag_bps: 5,
            cost_drag_dollars: 5,
            n_trades: 12,
            notes: [],
          },
          {
            capital: 500_000,
            projected_pnl: 1850,
            cost_drag_bps: 12,
            cost_drag_dollars: 50,
            n_trades: 12,
            notes: [],
          },
        ],
        notes: [],
      },
    ],
    aggregate: {
      diversified_book_pnl_at_50k_total: 215.4,
      best_strategy: "MOMENTUM_V2",
      worst_strategy: "MOMENTUM_V2",
      n_strategies_positive: 1,
      n_strategies_total: 1,
    },
  },
};

describe("BaselineReportsPage", () => {
  it("renders OFF state when baseline disabled", async () => {
    mockFetch((url) => {
      if (url.includes("/api/baseline/state"))
        return { enabled: false, books: [], tick_count: 0 };
      return {};
    });
    renderRoot();
    await waitFor(() => {
      expect(screen.getByText(/SUBSYSTEM OFF/i)).toBeInTheDocument();
    });
    expect(screen.getByText(/Settings → Baseline/i)).toBeInTheDocument();
  });

  it("renders report detail when subsystem is on and a report exists", async () => {
    mockFetch((url) => {
      if (url.includes("/api/baseline/state"))
        return {
          enabled: true,
          tick_count: 50,
          paused_books: [],
          tracked_orders: 0,
          books: [],
        };
      // Match /reports/{iso_week} BEFORE the list path (specific first)
      if (/\/api\/baseline\/reports\/[^?]+/.test(url))
        return REPORT_PAYLOAD;
      if (url.includes("/api/baseline/reports"))
        return {
          enabled: true,
          period_kind: null,
          reports: [
            {
              id: 1,
              tenant_id: "default",
              period_kind: "WEEKLY",
              period_label: "2026-W20",
              iso_week: "2026-W20",
              week_start: "2026-05-11",
              week_end: "2026-05-17",
              generated_at: "2026-05-17T17:00:00Z",
              narrative_present: true,
            },
          ],
        };
      return {};
    });
    renderRoot();
    await waitFor(
      () => {
        expect(screen.getAllByText(/MOMENTUM_V2/).length).toBeGreaterThan(0);
      },
      { timeout: 4000 },
    );
    // 4 tier columns
    expect(screen.getByText(/\$5,000/)).toBeInTheDocument();
    expect(screen.getByText(/\$25,000/)).toBeInTheDocument();
    expect(screen.getByText(/\$100,000/)).toBeInTheDocument();
    expect(screen.getByText(/\$500,000/)).toBeInTheDocument();
    // narrative
    expect(screen.getByText(/Strong week\./)).toBeInTheDocument();
  });

  // ───────────────── P.41.I — period_kind chip switch ─────────────────

  it("clicking the MONTHLY chip fetches with ?period_kind=MONTHLY", async () => {
    const calledUrls: string[] = [];
    mockFetch((url) => {
      calledUrls.push(url);
      if (url.includes("/api/baseline/state"))
        return {
          enabled: true,
          tick_count: 1,
          paused_books: [],
          tracked_orders: 0,
          books: [],
        };
      // List endpoint — return MONTHLY row when called with MONTHLY
      // filter; otherwise empty.
      if (/\/api\/baseline\/reports\?[^/]*period_kind=MONTHLY/.test(url)) {
        return {
          enabled: true,
          period_kind: "MONTHLY",
          reports: [
            {
              id: 7,
              tenant_id: "default",
              period_kind: "MONTHLY",
              period_label: "2026-05",
              iso_week: "2026-W20",
              week_start: "2026-05-01",
              week_end: "2026-05-31",
              generated_at: "2026-05-31T17:00:00Z",
              narrative_present: false,
            },
          ],
        };
      }
      if (url.includes("/api/baseline/reports?")) {
        return { enabled: true, period_kind: null, reports: [] };
      }
      // Detail endpoint for MONTHLY/2026-05
      if (/\/api\/baseline\/reports\/MONTHLY\/2026-05/.test(url))
        return {
          ...REPORT_PAYLOAD,
          period_kind: "MONTHLY",
          period_label: "2026-05",
          payload: {
            ...REPORT_PAYLOAD.payload,
            period_kind: "MONTHLY",
            period_label: "2026-05",
          },
        };
      return {};
    });
    renderRoot();
    // Wait for chip row to render
    const monthlyChip = await screen.findByRole("button", {
      name: /^MONTHLY$/i,
    });
    fireEvent.click(monthlyChip);
    await waitFor(() => {
      expect(
        calledUrls.some((u) => u.includes("period_kind=MONTHLY")),
      ).toBe(true);
    });
  });


  it("Generate Report Now button issues a POST", async () => {
    let postedUrl = "";
    mockFetch((url, init) => {
      if (init?.method === "POST" && url.includes("/api/baseline/reports/generate")) {
        postedUrl = url;
        return {
          status: "ok",
          iso_week: "2026-W20",
          report_id: 1,
          artifact_path: null,
          n_strategies: 1,
          narrative_present: true,
        };
      }
      if (url.includes("/api/baseline/state"))
        return {
          enabled: true,
          tick_count: 1,
          paused_books: [],
          tracked_orders: 0,
          books: [],
        };
      if (url.includes("/api/baseline/reports?"))
        return { enabled: true, period_kind: null, reports: [] };
      return {};
    });
    renderRoot();
    const button = await screen.findByRole("button", {
      name: /Generate Report Now/i,
    });
    fireEvent.click(button);
    await waitFor(() => {
      expect(postedUrl).toContain("/api/baseline/reports/generate");
    });
    // P.41.I — generate POST includes period_kind query param.
    expect(postedUrl).toContain("period_kind=WEEKLY");
  });
});
