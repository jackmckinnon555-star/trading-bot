/**
 * P.99 — WS frames refresh every P&L headline (this system's total, the daily
 * bars, the equity curves, today's summary), wherever the app is showing.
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

import { useHeaderPnlWiring } from "./useHeaderPnlWiring";
import { ACCOUNT_KEY } from "./useAccount";

function setup() {
  const qc = new QueryClient();
  const spy = vi.spyOn(qc, "invalidateQueries");
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
  renderHook(() => useHeaderPnlWiring(), { wrapper });
  return spy;
}

function keys(spy: ReturnType<typeof setup>): string[] {
  return spy.mock.calls.map((c) =>
    JSON.stringify((c[0] as { queryKey?: unknown } | undefined)?.queryKey),
  );
}

const HEADER = [
  JSON.stringify(ACCOUNT_KEY),
  JSON.stringify(["own-daily-pnl"]),
  JSON.stringify(["equity-curve"]),
  JSON.stringify(["summary", "today"]),
];

beforeEach(() => {
  handler = null;
});

describe("useHeaderPnlWiring", () => {
  it("a TRADES frame refreshes this system's total, the daily bars, the curves and today's summary", () => {
    const spy = setup();
    act(() => handler!({ topic: "TRADES", seq: 1, payload: {} }));
    for (const k of HEADER) expect(keys(spy)).toContain(k);
  });

  it("an EQUITY frame refreshes the same figures", () => {
    const spy = setup();
    act(() => handler!({ topic: "EQUITY", seq: 1, payload: {} }));
    for (const k of HEADER) expect(keys(spy)).toContain(k);
  });

  it("other topics leave the headline figures alone", () => {
    const spy = setup();
    act(() => handler!({ topic: "KPI", seq: 1, payload: {} }));
    expect(spy).not.toHaveBeenCalled();
  });

  it("keeps refreshing after a backend restart resets seq to 1", () => {
    const spy = setup();
    act(() => handler!({ topic: "TRADES", seq: 350, payload: {} }));
    const after = spy.mock.calls.length;
    act(() => handler!({ topic: "TRADES", seq: 1, payload: {} }));
    expect(spy.mock.calls.length).toBeGreaterThan(after);
  });
});
