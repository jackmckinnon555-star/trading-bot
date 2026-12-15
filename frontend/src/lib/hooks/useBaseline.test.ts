/**
 * P.41.K — useBaselineState polling configuration.
 *
 * Regression context: React Query's default behaviour pauses
 * interval-based refetches when the tab loses focus. Operators
 * reported the baseline tick counter "freezing at 2-10s" — switching
 * to another tab paused the 5s poll. We flipped
 * `refetchIntervalInBackground: true` so the counter keeps advancing
 * regardless of tab focus.
 *
 * This test mocks `useQuery` to capture the options object and
 * asserts the polling configuration is exactly what we want.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { renderHook } from "@testing-library/react";

let capturedOptions: Record<string, unknown> | null = null;

vi.mock("@tanstack/react-query", () => ({
  useQuery: (opts: Record<string, unknown>) => {
    capturedOptions = opts;
    return { data: undefined, isLoading: false, error: null } as unknown;
  },
  useMutation: () => ({ mutate: vi.fn(), mutateAsync: vi.fn() }),
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}));

import { useBaselineState } from "./useBaseline";

describe("useBaselineState", () => {
  beforeEach(() => {
    capturedOptions = null;
  });

  it("polls every 5 seconds with zero staleTime", () => {
    renderHook(() => useBaselineState());
    expect(capturedOptions).not.toBeNull();
    expect(capturedOptions?.refetchInterval).toBe(5_000);
    expect(capturedOptions?.staleTime).toBe(0);
  });

  it("keeps polling when the tab is backgrounded", () => {
    // P.41.K — the critical assertion. Without this option, React Query
    // pauses the 5s interval on tab-blur and operators see a "frozen"
    // tick counter when they return.
    renderHook(() => useBaselineState());
    expect(capturedOptions?.refetchIntervalInBackground).toBe(true);
  });

  it("honours opts.failFast for retry count", () => {
    renderHook(() => useBaselineState({ failFast: true }));
    expect(capturedOptions?.retry).toBe(0);

    renderHook(() => useBaselineState());
    expect(capturedOptions?.retry).toBe(1);
  });
});
