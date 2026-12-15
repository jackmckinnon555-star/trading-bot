/**
 * P.96 B2 — stale `can_live` after the most common remedy.
 *
 * The operator saves + verifies their LIVE key, the Go LIVE panel flips its
 * gate to PASS (it polls), and the header dropdown still showed LIVE blocked
 * with stale reasons until a reload — because neither useStoreCredentials
 * nor useCredentialTest invalidated the `["mode"]` / `["live-readiness"]`
 * queries. Two surfaces disagreeing about one lock. These tests pin the
 * invalidations so the drift class cannot recur silently.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";

import { useDeleteCredential, useStoreCredentials } from "./useSettings";
import { useCredentialTest } from "./useCredentialTest";

let originalFetch: typeof fetch;

beforeEach(() => {
  originalFetch = global.fetch;
  global.fetch = vi.fn(() =>
    Promise.resolve(
      new Response(JSON.stringify({ ok: true, stored: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  ) as unknown as typeof fetch;
});
afterEach(() => {
  global.fetch = originalFetch;
  vi.clearAllMocks();
});

function harness() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const spy = vi.spyOn(qc, "invalidateQueries");
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
  return { spy, wrapper };
}

function invalidatedKeys(spy: { mock: { calls: unknown[][] } }): string[] {
  return spy.mock.calls
    .map(
      (c) =>
        (c[0] as { queryKey?: readonly unknown[] } | undefined)?.queryKey,
    )
    .filter((k): k is readonly unknown[] => Boolean(k))
    .map((k) => JSON.stringify(k));
}

describe("P.96 B2 — credential mutations refresh the LIVE lock surfaces", () => {
  it("useStoreCredentials invalidates ['mode'] + ['live-readiness']", async () => {
    const { spy, wrapper } = harness();
    const { result } = renderHook(() => useStoreCredentials(), { wrapper });
    await result.current.mutateAsync([
      { name: "alpaca_live_key", value: "x" },
    ]);
    await waitFor(() => {
      const keys = invalidatedKeys(spy);
      expect(keys).toContain(JSON.stringify(["mode"]));
      expect(keys).toContain(JSON.stringify(["live-readiness"]));
    });
  });

  it("useCredentialTest invalidates ['mode'] + ['live-readiness']", async () => {
    const { spy, wrapper } = harness();
    const { result } = renderHook(() => useCredentialTest(), { wrapper });
    await result.current.mutateAsync("alpaca_live");
    await waitFor(() => {
      const keys = invalidatedKeys(spy);
      expect(keys).toContain(JSON.stringify(["mode"]));
      expect(keys).toContain(JSON.stringify(["live-readiness"]));
    });
  });

  it("useDeleteCredential invalidates ['mode'] + ['live-readiness'] (the delete path clears live_key_verified)", async () => {
    const { spy, wrapper } = harness();
    const { result } = renderHook(() => useDeleteCredential(), { wrapper });
    await result.current.mutateAsync("alpaca_live_key");
    await waitFor(() => {
      const keys = invalidatedKeys(spy);
      expect(keys).toContain(JSON.stringify(["mode"]));
      expect(keys).toContain(JSON.stringify(["live-readiness"]));
    });
  });
});
