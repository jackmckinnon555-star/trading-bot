/**
 * Dashboard smoke (P.19) — confirms the single-page layout renders the
 * four core sections without throwing. Live data is mocked at the fetch
 * layer.
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import Dashboard from "./Dashboard";

let originalFetch: typeof fetch;

function mockFetch() {
  global.fetch = vi.fn((input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    let body: unknown = {};
    if (url.includes("/api/audit/recent")) {
      body = { status: "ok", items: [] };
    } else if (url.includes("/api/audit/llm-cost")) {
      body = { status: "no_governor" };
    } else if (url.includes("/api/health")) {
      body = {
        status: "OK",
        engine: { running: true, killed: false, paused: false },
        uptime_seconds: 12,
      };
    } else if (url.includes("/api/trades")) {
      body = [];
    } else if (url.includes("/api/strategies")) {
      body = {
        status: "ok",
        tenant_id: "default",
        running: true,
        paused: false,
        strategies: [],
      };
    } else if (url.includes("/api/symbols/active")) {
      body = { status: "ok", symbols: [] };
    } else if (url.includes("/api/analytics/stats")) {
      body = { status: "no_data", strategy_id: "MOMENTUM_DEMO", window: "all", n_trades: 0, hint: "No closed trades yet." };
    } else if (url.includes("/api/analytics/kpis")) {
      body = {
        trades: 0,
        wins: 0,
        losses: 0,
        win_rate: 0,
        total_pnl: 0,
        realized_pnl: 0,
        unrealized_pnl: 0,
        avg_win: 0,
        avg_loss: 0,
        profit_factor: 0,
        sharpe: 0,
        max_drawdown_pct: 0,
        avg_slippage_bps: 0,
      };
    }
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
  }) as unknown as typeof fetch;
}

beforeEach(() => {
  originalFetch = global.fetch;
  mockFetch();
});
afterEach(() => {
  global.fetch = originalFetch;
});

function withClient(ui: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  return <QueryClientProvider client={qc}>{ui}</QueryClientProvider>;
}

describe("Dashboard", () => {
  afterEach(() => {
    // P.77.C2 — view mode persists in localStorage; reset between tests.
    localStorage.removeItem("tra:view-mode");
  });

  it("renders the hero + core Simple sections by default (P.77.C2)", () => {
    render(withClient(<Dashboard />));
    // The money-first hero renders FIRST.
    expect(screen.getByTestId("hero-card")).toBeInTheDocument();
    expect(screen.getByTestId("hero-money")).toBeInTheDocument();
    expect(screen.getByText("WHAT'S RUNNING")).toBeInTheDocument();
    expect(screen.getByText("WHAT'S GATED")).toBeInTheDocument();
    expect(screen.getByText("WHAT'S RECOMMENDED")).toBeInTheDocument();
    expect(screen.getByText("STATUS")).toBeInTheDocument();
    expect(screen.getByText("LIVE DECISIONS")).toBeInTheDocument();
    expect(screen.getByText("EQUITY CURVE — TODAY")).toBeInTheDocument();
    expect(screen.getByText("P&L BY SYMBOL — TODAY")).toBeInTheDocument();
    // P.41.J — section headers explicitly relabelled to "(incl. baseline)"
    // so the operator understands baseline trades are merged in.
    expect(
      screen.getByText("OPEN POSITIONS (incl. baseline)"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("TODAY'S TRADES (incl. baseline)"),
    ).toBeInTheDocument();
    // Advanced-only panels are HIDDEN in the default Simple view…
    // P.98 — the `roi` section is now "STRATEGY EVIDENCE"; the old
    // "EXPECTED ANNUAL P&L · CITED" forecast was a fabrication and is gone.
    expect(screen.queryByText("STRATEGY EVIDENCE")).not.toBeInTheDocument();
    expect(
      screen.queryByText("PERFORMANCE STATS · RESEARCH-BACKED"),
    ).not.toBeInTheDocument();
    // …but the door to them is visible.
    expect(screen.getByTestId("show-advanced-panels")).toBeInTheDocument();
  });

  it("renders the advanced panels in Advanced view (P.77.C2)", () => {
    localStorage.setItem("tra:view-mode", "advanced");
    render(withClient(<Dashboard />));
    expect(screen.getByText("STRATEGY EVIDENCE")).toBeInTheDocument();
    expect(
      screen.getByText("PERFORMANCE STATS · RESEARCH-BACKED"),
    ).toBeInTheDocument();
    // The affordance button is gone (everything already shown).
    expect(
      screen.queryByTestId("show-advanced-panels"),
    ).not.toBeInTheDocument();
  });

  it("renders the KILL and PAUSE control buttons", () => {
    render(withClient(<Dashboard />));
    // P.32 — buttons now have descriptive aria-labels (e.g. "Kill all
    // trades and engage kill switch") so accessibility tools announce
    // the action; case-insensitive match still finds them.
    expect(screen.getByRole("button", { name: /kill/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /pause/i })).toBeInTheDocument();
  });

  it("shows the empty-state hint while waiting for the first decision", () => {
    render(withClient(<Dashboard />));
    // P.75 (B2) — mode-agnostic, OBSERVING-aware empty state.
    expect(
      screen.getByText(/no decisions logged yet/i),
    ).toBeInTheDocument();
  });
});
