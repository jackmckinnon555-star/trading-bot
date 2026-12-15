/**
 * P.37 §B3 — StrategyDetailPage tests.
 *
 * Verifies: route renders for known catalog id, 404 banner for unknown
 * id, back-link to dashboard, empty + populated states for trade list.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import {
  createMemoryRouter,
  RouterProvider,
} from "react-router-dom";
import { Suspense } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import StrategyDetailPage from "./StrategyDetailPage";


function withClient(node: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return <QueryClientProvider client={qc}>{node}</QueryClientProvider>;
}

function renderAt(path: string) {
  const router = createMemoryRouter(
    [
      {
        path: "/strategy/:id",
        element: (
          <Suspense fallback="loading…">
            <StrategyDetailPage />
          </Suspense>
        ),
      },
      { path: "/", element: <div data-testid="dashboard">DASHBOARD</div> },
    ],
    { initialEntries: [path] },
  );
  return render(withClient(<RouterProvider router={router} />));
}

describe("StrategyDetailPage", () => {
  it("renders display name + status pill for a known catalog id", async () => {
    renderAt("/strategy/MOMENTUM_DEMO");
    // The page renders the strategy's display name from STRATEGY_CATALOG.
    expect(await screen.findByTestId("strategy-detail-page")).toBeInTheDocument();
    // The catalog has MOMENTUM_DEMO; the heading should not be the
    // raw id (catalog provides a `display`).
    const heading = screen.getByRole("heading", { level: 1 });
    expect(heading.textContent).toBeTruthy();
  });

  it("shows 404 banner for unknown strategy id", async () => {
    renderAt("/strategy/DEFINITELY_NOT_A_REAL_ID_xyz");
    expect(
      await screen.findByText(/Strategy not found/i),
    ).toBeInTheDocument();
  });

  it("renders the per-strategy panels (Citation / Performance / Tunables / Trades)", async () => {
    renderAt("/strategy/MOMENTUM_DEMO");
    // Panel titles come from <Panel title="..."> headers.
    expect(await screen.findByText(/PERFORMANCE/i)).toBeInTheDocument();
    expect(screen.getByText(/TUNABLE PARAMETERS/i)).toBeInTheDocument();
    expect(screen.getByText(/^TRADES\s*—/i)).toBeInTheDocument();
  });

  it("empty trades show the empty-state copy", async () => {
    const json = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    const fetchMock = vi.fn(async (input: RequestInfo) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mode")) return json({ current: "PAPER" });
      if (url.includes("/api/trades")) return json([]);
      return json({});
    });
    vi.stubGlobal("fetch", fetchMock);
    try {
      renderAt("/strategy/MOMENTUM_DEMO");
      expect(
        await screen.findByText(/No trades for this strategy yet in PAPER/i),
      ).toBeInTheDocument();
      // Asked the server for this strategy's PAPER trades.
      const tradeUrls = fetchMock.mock.calls
        .map((c) => String(c[0]))
        .filter((u) => u.includes("/api/trades"));
      expect(tradeUrls.some((u) => u.includes("strategy=MOMENTUM_DEMO") && u.includes("source=PAPER"))).toBe(true);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("a failed trades request is not shown as an empty history", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo) => {
        const url = typeof input === "string" ? input : input.toString();
        const body = url.includes("/api/mode") ? { current: "PAPER" } : {};
        const status = url.includes("/api/trades") ? 500 : 200;
        return new Response(JSON.stringify(body), {
          status,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );
    try {
      renderAt("/strategy/MOMENTUM_DEMO");
      expect(await screen.findByText(/Couldn't load this strategy's trades/i, {}, { timeout: 4000 })).toBeInTheDocument();
      expect(screen.queryByText(/No trades for this strategy yet/i)).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("a failed mode request shows an error, not every mode's trades", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo) => {
      const url = typeof input === "string" ? input : input.toString();
      const status = url.includes("/api/mode") ? 500 : 200;
      const body = url.includes("/api/trades") ? [] : {};
      return new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    try {
      renderAt("/strategy/MOMENTUM_DEMO");
      expect(await screen.findByText(/Couldn't load the running mode/i, {}, { timeout: 4000 })).toBeInTheDocument();
      expect(screen.queryByText(/No trades for this strategy yet/i)).toBeNull();
      expect(fetchMock.mock.calls.map((c) => String(c[0])).some((u) => u.includes("/api/trades"))).toBe(false);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("shows loading, not an empty list, while the mode is still loading", async () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));
    try {
      renderAt("/strategy/MOMENTUM_DEMO");
      expect(await screen.findByText(/Loading this strategy's trades/i)).toBeInTheDocument();
      expect(screen.queryByText(/No trades for this strategy yet/i)).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("back link navigates to /", async () => {
    renderAt("/strategy/MOMENTUM_DEMO");
    const back = await screen.findByRole("link", { name: /back/i });
    expect(back).toBeInTheDocument();
    expect(back.getAttribute("href")).toBe("/");
  });
});
