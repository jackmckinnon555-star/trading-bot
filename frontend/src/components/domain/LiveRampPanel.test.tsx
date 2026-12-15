/**
 * LiveRampPanel smoke + interaction tests (P.16.6).
 *
 * Uses MSW-style fetch mocking via a wrapped fetch override since the
 * project doesn't ship MSW. Each test mounts the panel with a controlled
 * fake fetch response, asserts the rendered state, and verifies that
 * mutations POST to the right endpoint.
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { LiveRampPanel } from "./LiveRampPanel";


function withClient(ui: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  return (
    <QueryClientProvider client={qc}>{ui}</QueryClientProvider>
  );
}


let originalFetch: typeof fetch;
const fetchCalls: { url: string; init?: RequestInit }[] = [];


function mockFetch(handler: (url: string, init?: RequestInit) => unknown) {
  global.fetch = vi.fn(
    (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      fetchCalls.push({ url, init });
      const body = handler(url, init);
      return Promise.resolve(
        new Response(JSON.stringify(body ?? {}), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    },
  ) as unknown as typeof fetch;
}


beforeEach(() => {
  originalFetch = global.fetch;
  fetchCalls.length = 0;
});


afterEach(() => {
  global.fetch = originalFetch;
});


// ─────────────────────────── empty / no_ramp ───────────────────────────


describe("LiveRampPanel", () => {
  it("renders 'Loading ramp state…' initially", () => {
    mockFetch(() => ({ status: "ok", week_caps: [0.0025], rows: [] }));
    render(withClient(<LiveRampPanel />));
    expect(screen.getByText(/loading ramp state/i)).toBeTruthy();
  });

  it("renders 'not running' when status=no_ramp", async () => {
    mockFetch(() => ({ status: "no_ramp", rows: [] }));
    render(withClient(<LiveRampPanel />));
    await waitFor(() =>
      expect(screen.getByText(/ramp allocator not running/i)).toBeTruthy(),
    );
  });

  it("renders 'No strategies registered yet' when rows=[]", async () => {
    mockFetch(() => ({
      status: "ok",
      week_caps: [0.0025, 0.0050, 0.0075, 0.0100],
      rows: [],
    }));
    render(withClient(<LiveRampPanel />));
    await waitFor(() =>
      expect(screen.getByText(/no strategies registered yet/i)).toBeTruthy(),
    );
  });

  // ─────────────────────────── populated rows ───────────────────────────

  it("renders one row per strategy with current pct", async () => {
    mockFetch(() => ({
      status: "ok",
      week_caps: [0.0025, 0.0050, 0.0075, 0.0100],
      rows: [
        {
          strategy_id: "MOMENTUM_V2",
          started_at: "2026-04-01T00:00:00+00:00",
          paused: false,
          override_pct: null,
          week: 4,
          current_pct: 0.0100,
        },
        {
          strategy_id: "LLM_EVENT",
          started_at: null,
          paused: false,
          override_pct: null,
          week: 0,
          current_pct: 0.0,
        },
      ],
    }));
    render(withClient(<LiveRampPanel />));
    await waitFor(() => screen.getByText("MOMENTUM_V2"));
    expect(screen.getByText("MOMENTUM_V2")).toBeTruthy();
    expect(screen.getByText("LLM_EVENT")).toBeTruthy();
    // Week-4 row shows 1.00%
    expect(screen.getByText("1.00%")).toBeTruthy();
    // Pre-live row shows the START button.
    const startBtns = screen.getAllByText("START");
    expect(startBtns.length).toBeGreaterThan(0);
  });

  it("clicking START posts to /ramp/start", async () => {
    mockFetch(() => ({
      status: "ok",
      week_caps: [0.0025, 0.0050, 0.0075, 0.0100],
      rows: [
        {
          strategy_id: "LLM_EVENT",
          started_at: null,
          paused: false,
          override_pct: null,
          week: 0,
          current_pct: 0.0,
        },
      ],
    }));
    render(withClient(<LiveRampPanel />));
    await waitFor(() => screen.getByText("LLM_EVENT"));
    fireEvent.click(screen.getByText("START"));
    await waitFor(() =>
      expect(
        fetchCalls.some(
          (c) =>
            c.url.endsWith("/api/strategies/LLM_EVENT/ramp/start")
            && c.init?.method === "POST",
        ),
      ).toBe(true),
    );
  });

  it("paused row shows RESUME, not PAUSE", async () => {
    mockFetch(() => ({
      status: "ok",
      week_caps: [0.0025],
      rows: [
        {
          strategy_id: "EARNINGS_SHORT_VOL",
          started_at: "2026-04-01T00:00:00+00:00",
          paused: true,
          paused_at: "2026-04-15T00:00:00+00:00",
          override_pct: null,
          week: 2,
          current_pct: 0.0050,
        },
      ],
    }));
    render(withClient(<LiveRampPanel />));
    await waitFor(() => screen.getByText("EARNINGS_SHORT_VOL"));
    expect(screen.getByText("RESUME")).toBeTruthy();
    expect(screen.queryByText("PAUSE")).toBeNull();
  });

  it("override row shows CLEAR OVERRIDE", async () => {
    mockFetch(() => ({
      status: "ok",
      week_caps: [0.0025],
      rows: [
        {
          strategy_id: "PAIRS_STAT_ARB",
          started_at: "2026-04-01T00:00:00+00:00",
          paused: false,
          override_pct: 0.0030,
          week: 4,
          current_pct: 0.0030,
        },
      ],
    }));
    render(withClient(<LiveRampPanel />));
    await waitFor(() => screen.getByText("PAIRS_STAT_ARB"));
    expect(screen.getByText("CLEAR OVERRIDE")).toBeTruthy();
  });
});
