/**
 * BaselineSettingsPanel smoke (P.41.H.D).
 *
 * Coverage:
 *   1. Renders with hydrated values from /api/settings/baseline.
 *   2. Save button POSTs the patch.
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { BaselineSettingsPanel } from "./BaselineSettingsPanel";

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

function mockFetch(handler: (url: string, init?: RequestInit) => unknown) {
  global.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const body = handler(url, init);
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

describe("BaselineSettingsPanel", () => {
  it("hydrates inputs from /api/settings/baseline", async () => {
    mockFetch((url) => {
      if (url.includes("/api/settings/baseline"))
        return {
          enabled: true,
          starting_equity: 12_345,
          capital_tiers: [5_000, 25_000],
          drawdown_pause_pct: 0.25,
        };
      if (url.includes("/api/baseline/state"))
        return { enabled: true, books: [], tick_count: 0 };
      return {};
    });
    render(withProviders(<BaselineSettingsPanel />));
    const eqInput = (await screen.findByLabelText(
      /baseline-starting-equity/,
    )) as HTMLInputElement;
    await waitFor(() => {
      expect(eqInput.value).toBe("12345");
    });
    const tiersInput = (await screen.findByLabelText(
      /baseline-capital-tiers/,
    )) as HTMLInputElement;
    expect(tiersInput.value).toBe("5000, 25000");
  });

  it("Save button POSTs the patch", async () => {
    let postedBody: any = null;
    mockFetch((url, init) => {
      if (init?.method === "POST" && url.includes("/api/settings/baseline")) {
        postedBody = init.body
          ? JSON.parse(init.body as string)
          : null;
        return {
          enabled: true,
          starting_equity: 20_000,
          capital_tiers: [10_000, 50_000],
          drawdown_pause_pct: 0.25,
        };
      }
      if (url.includes("/api/settings/baseline"))
        return {
          enabled: false,
          starting_equity: 10_000,
          capital_tiers: [5_000, 25_000, 100_000, 500_000],
          drawdown_pause_pct: 0.25,
        };
      if (url.includes("/api/baseline/state"))
        return { enabled: false, books: [], tick_count: 0 };
      return {};
    });
    render(withProviders(<BaselineSettingsPanel />));
    const eqInput = (await screen.findByLabelText(
      /baseline-starting-equity/,
    )) as HTMLInputElement;
    await waitFor(() => {
      expect(eqInput.value).toBe("10000");
    });
    fireEvent.change(eqInput, { target: { value: "20000" } });
    const tiersInput = (await screen.findByLabelText(
      /baseline-capital-tiers/,
    )) as HTMLInputElement;
    fireEvent.change(tiersInput, { target: { value: "10000, 50000" } });
    const save = screen.getByRole("button", { name: /SAVE/i });
    fireEvent.click(save);
    await waitFor(() => {
      expect(postedBody).not.toBeNull();
    });
    expect(postedBody.starting_equity).toBe(20_000);
    expect(postedBody.capital_tiers).toEqual([10_000, 50_000]);
  });
});
