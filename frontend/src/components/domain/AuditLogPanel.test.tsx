/**
 * AuditLogPanel smoke + filter-chip + LLM cost-bar tests (P.17.6).
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AuditLogPanel } from "./AuditLogPanel";


function withClient(ui: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  return <QueryClientProvider client={qc}>{ui}</QueryClientProvider>;
}


let originalFetch: typeof fetch;
const fetchCalls: { url: string; init?: RequestInit }[] = [];


function mockFetch(handler: (url: string) => unknown) {
  global.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    fetchCalls.push({ url, init });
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
  fetchCalls.length = 0;
});


afterEach(() => {
  global.fetch = originalFetch;
});


describe("AuditLogPanel", () => {
  it("renders empty state when no rows", async () => {
    mockFetch((url) => {
      if (url.includes("/api/audit/llm-cost")) {
        return { status: "ok", cumulative_usd: 0, budget_usd: 250,
                  pct_of_budget: 0, action: "OK" };
      }
      return { status: "ok", items: [] };
    });
    render(withClient(<AuditLogPanel />));
    await waitFor(() =>
      expect(screen.getByText(/no entries match the current filter/i)).toBeTruthy(),
    );
  });

  it("renders rows with action + payload summary", async () => {
    mockFetch((url) => {
      if (url.includes("/api/audit/llm-cost")) {
        return { status: "no_governor" };
      }
      return {
        status: "ok",
        items: [
          {
            id: 1,
            ts: "2026-04-29T13:30:00",
            action: "LLM_THESIS_REJECTED",
            user: "system",
            payload: { strategy_id: "LLM_EVENT", symbol: "AAPL", reason: "json_decode" },
          },
          {
            id: 2,
            ts: "2026-04-29T13:31:00",
            action: "HITL_REVIEW_REQUESTED",
            user: "system",
            payload: { strategy_id: "LLM_EVENT", symbol: "MSFT" },
          },
        ],
      };
    });
    render(withClient(<AuditLogPanel />));
    await waitFor(() => screen.getByText("LLM_THESIS_REJECTED"));
    expect(screen.getByText("HITL_REVIEW_REQUESTED")).toBeTruthy();
    expect(screen.getByText(/symbol=AAPL/)).toBeTruthy();
  });

  it("filter chips re-fetch with action_prefix", async () => {
    mockFetch((url) => {
      if (url.includes("/api/audit/llm-cost")) {
        return { status: "no_governor" };
      }
      return { status: "ok", items: [] };
    });
    render(withClient(<AuditLogPanel />));
    await waitFor(() => screen.getByText(/no entries match/i));
    fetchCalls.length = 0;
    fireEvent.click(screen.getByText("HITL"));
    await waitFor(() =>
      expect(
        fetchCalls.some((c) =>
          c.url.includes("/api/audit/recent") && c.url.includes("action_prefix=HITL_"),
        ),
      ).toBe(true),
    );
  });

  it("LLM cost bar renders with budget percentage", async () => {
    mockFetch((url) => {
      if (url.includes("/api/audit/llm-cost")) {
        return {
          status: "ok",
          cumulative_usd: 200,
          budget_usd: 250,
          pct_of_budget: 0.80,
          action: "WARN",
          reason: "approaching cap",
          daily: {},
        };
      }
      return { status: "ok", items: [] };
    });
    render(withClient(<AuditLogPanel defaultFilter="LLM" />));
    await waitFor(() => screen.getByText(/LLM SPEND/i));
    expect(screen.getByText(/\$200\.00 \/ \$250/)).toBeTruthy();
    expect(screen.getByText(/WARN/)).toBeTruthy();
  });

  it("strategy_id dropdown narrows visible rows (P.41.G G1)", async () => {
    mockFetch((url) => {
      if (url.includes("/api/audit/llm-cost")) {
        return { status: "no_governor" };
      }
      return {
        status: "ok",
        items: [
          {
            id: 1,
            ts: "2026-04-29T13:30:00",
            action: "STRATEGY_TRADE_SUBMITTED",
            user: "system",
            payload: { strategy_id: "MOMENTUM_V2", symbol: "AAPL" },
          },
          {
            id: 2,
            ts: "2026-04-29T13:31:00",
            action: "STRATEGY_PROPOSAL_SKIPPED",
            user: "system",
            payload: { strategy_id: "CALENDAR_SEASONALITY", symbol: "SPY" },
          },
        ],
      };
    });
    render(withClient(<AuditLogPanel />));
    await waitFor(() => screen.getByText("STRATEGY_TRADE_SUBMITTED"));
    expect(screen.getByText("STRATEGY_PROPOSAL_SKIPPED")).toBeTruthy();
    // Both options + the "all" sentinel should appear in the dropdown.
    const dd = screen.getByRole("combobox", {
      name: /Filter audit log by strategy_id/i,
    });
    expect(dd).toBeTruthy();
    fireEvent.change(dd, { target: { value: "MOMENTUM_V2" } });
    // After narrowing, the CALENDAR row should disappear.
    await waitFor(() =>
      expect(screen.queryByText("STRATEGY_PROPOSAL_SKIPPED")).toBeNull(),
    );
    expect(screen.getByText("STRATEGY_TRADE_SUBMITTED")).toBeTruthy();
  });

  it("LLM cost bar hidden when governor is unavailable", async () => {
    mockFetch((url) => {
      if (url.includes("/api/audit/llm-cost")) {
        return { status: "no_governor" };
      }
      return { status: "ok", items: [] };
    });
    render(withClient(<AuditLogPanel defaultFilter="LLM" />));
    await waitFor(() => screen.getByText(/no entries match/i));
    expect(screen.queryByText(/LLM SPEND/i)).toBeNull();
  });
});
