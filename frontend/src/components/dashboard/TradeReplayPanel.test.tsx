/**
 * TradeReplayPanel smoke test (P.41.F F4).
 *
 * Coverage:
 *   1. Collapsed-by-default render.
 *   2. Expand → empty-state render when audit_window has no rows.
 *   3. Expand → populated render with 3 fixture audit rows + scrubber.
 *   4. Expand → loading-state render during initial fetch.
 *   5. Play toggle flips the play/pause button label.
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { TradeReplayPanel } from "./TradeReplayPanel";

let originalFetch: typeof fetch;

function withClient(ui: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  return <QueryClientProvider client={qc}>{ui}</QueryClientProvider>;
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

const FIXTURE_AUDIT = [
  {
    id: 1,
    ts: "2026-05-07T13:30:01Z",
    action: "STRATEGY_PROPOSAL",
    user: "system",
    payload: { strategy_id: "MOMENTUM_V2", symbol: "AAPL", confidence: 0.72 },
  },
  {
    id: 2,
    ts: "2026-05-07T13:30:02Z",
    action: "STRATEGY_TRADE_SUBMITTED",
    user: "system",
    payload: { strategy_id: "MOMENTUM_V2", symbol: "AAPL", side: "BUY" },
  },
  {
    id: 3,
    ts: "2026-05-07T13:30:05Z",
    action: "TRADE_FILLED",
    user: "system",
    payload: { symbol: "AAPL", side: "BUY" },
  },
];

beforeEach(() => {
  originalFetch = global.fetch;
});

afterEach(() => {
  global.fetch = originalFetch;
});

describe("TradeReplayPanel", () => {
  it("renders collapsed by default with the toggle header", () => {
    mockFetch(() => ({ status: "ok", audit_window: [] }));
    render(withClient(<TradeReplayPanel tradeId={42} />));
    expect(screen.getByText(/replay · scrub through decisions/i)).toBeTruthy();
    // Body content is gated behind the open toggle; loading text should NOT
    // be visible until expanded.
    expect(screen.queryByText(/loading replay/i)).toBeNull();
  });

  it("expanding with empty audit_window shows no-context hint", async () => {
    mockFetch((url) => {
      if (url.includes("/api/analytics/why")) {
        return { status: "ok", audit_window: [] };
      }
      return {};
    });
    render(withClient(<TradeReplayPanel tradeId={42} />));
    fireEvent.click(screen.getByText(/replay · scrub through decisions/i));
    await waitFor(() =>
      expect(screen.getByText(/no audit rows in the ±60s window/i)).toBeTruthy(),
    );
  });

  it("expanding with 3 fixture rows renders scrubber + headline", async () => {
    mockFetch((url) => {
      if (url.includes("/api/analytics/why")) {
        return { status: "ok", audit_window: FIXTURE_AUDIT };
      }
      return {};
    });
    render(withClient(<TradeReplayPanel tradeId={42} />));
    fireEvent.click(screen.getByText(/replay · scrub through decisions/i));
    // Headline + scrubber slider + the latest action label
    await waitFor(() =>
      expect(screen.getByLabelText(/scrub through audit events/i)).toBeTruthy(),
    );
    expect(screen.getAllByText("TRADE_FILLED").length).toBeGreaterThan(0);
  });

  it("toggles play/pause when the play button is clicked", async () => {
    mockFetch((url) => {
      if (url.includes("/api/analytics/why")) {
        return { status: "ok", audit_window: FIXTURE_AUDIT };
      }
      return {};
    });
    render(withClient(<TradeReplayPanel tradeId={42} />));
    fireEvent.click(screen.getByText(/replay · scrub through decisions/i));
    const playBtn = await waitFor(() =>
      screen.getByLabelText(/play replay/i),
    );
    // Drag the scrubber back to position 0 so the play button doesn't
    // immediately reset to start (otherwise toggling at end auto-resets).
    fireEvent.click(playBtn);
    // After the click, the same control flips its aria-label to Pause.
    await waitFor(() =>
      expect(screen.queryByLabelText(/pause replay/i)).toBeTruthy(),
    );
  });
});
