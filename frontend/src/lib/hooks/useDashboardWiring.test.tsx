/**
 * P.99 — useDashboardWiring keeps refreshing the dashboard's own queries; the
 * P&L headline figures moved to useHeaderPnlWiring (mounted in AppFrame), so
 * they are refreshed once per frame, not twice.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";

let handler: ((frame: unknown) => void) | null = null;

vi.mock("../ws", () => ({
  subscribeFrames: (cb: (frame: unknown) => void) => {
    handler = cb;
    return () => {
      handler = null;
    };
  },
}));
vi.mock("../toast", () => ({
  toast: { error: vi.fn(), info: vi.fn(), warn: vi.fn() },
}));

import { useDashboardWiring } from "./useDashboardWiring";
import { ACCOUNT_KEY } from "./useAccount";

function setup() {
  const qc = new QueryClient();
  const spy = vi.spyOn(qc, "invalidateQueries");
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
  renderHook(() => useDashboardWiring(), { wrapper });
  return spy;
}

function keys(spy: ReturnType<typeof setup>): string[] {
  return spy.mock.calls.map((c) =>
    JSON.stringify((c[0] as { queryKey?: unknown } | undefined)?.queryKey),
  );
}

const HEADER_ONLY = [
  JSON.stringify(ACCOUNT_KEY),
  JSON.stringify(["own-daily-pnl"]),
  JSON.stringify(["equity-curve"]),
];

beforeEach(() => {
  handler = null;
});

describe("useDashboardWiring", () => {
  it("a TRADES frame refreshes the trade lists but leaves the headline figures to AppFrame", () => {
    const spy = setup();
    act(() => handler!({ topic: "TRADES", seq: 1, payload: {} }));
    expect(keys(spy)).toContain(JSON.stringify(["trades"]));
    for (const k of HEADER_ONLY) expect(keys(spy)).not.toContain(k);
  });

  it("an EQUITY frame refreshes the KPIs and the legacy equity key only", () => {
    const spy = setup();
    act(() => handler!({ topic: "EQUITY", seq: 1, payload: {} }));
    expect(keys(spy)).toContain(JSON.stringify(["kpis"]));
    expect(keys(spy)).toContain(JSON.stringify(["equity"]));
    for (const k of HEADER_ONLY) expect(keys(spy)).not.toContain(k);
  });
});
