/**
 * P.54 — useThoughts incremental polling.
 *
 * The BOT THINKING strip used to re-download the full 250-row stream
 * every 2s. The hook now passes `since_seq=<last max_seq>` after the
 * first fetch so only NEW thoughts transfer, merging client-side, and
 * resets to a full fetch when the backend's max_seq goes backwards
 * (app restart cleared the in-memory trace).
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { renderHook } from "@testing-library/react";
import type { Thought, ThoughtsResponse } from "../../types/thoughts";

let capturedOptions: Record<string, unknown> | null = null;

vi.mock("@tanstack/react-query", () => ({
  useQuery: (opts: Record<string, unknown>) => {
    capturedOptions = opts;
    return { data: undefined, isLoading: false, error: null } as unknown;
  },
}));

const apiGet = vi.fn();
vi.mock("../api", () => ({
  api: { get: (...args: unknown[]) => apiGet(...args) },
}));

import { useThoughts } from "./useThoughts";

function thought(seq: number, text: string): Thought {
  return {
    seq,
    ts: "2026-06-11T12:00:00+00:00",
    strategy_id: "S",
    kind: "skip",
    symbol: null,
    text,
    engine: "primary",
  };
}

function resp(stream: Thought[], maxSeq: number): ThoughtsResponse {
  return {
    status: "ok",
    now: "2026-06-11T12:00:00+00:00",
    strategies: [],
    stream,
    max_seq: maxSeq,
  };
}

beforeEach(() => {
  capturedOptions = null;
  apiGet.mockReset();
});

describe("useThoughts incremental polling", () => {
  it("first fetch is full, later fetches pass since_seq and merge", async () => {
    renderHook(() => useThoughts({ limit: 250 }));
    const queryFn = capturedOptions?.queryFn as () => Promise<ThoughtsResponse>;

    // Poll 1 — full fetch.
    apiGet.mockResolvedValueOnce(resp([thought(2, "b"), thought(1, "a")], 2));
    const r1 = await queryFn();
    expect(apiGet).toHaveBeenLastCalledWith("/api/thoughts?limit=250");
    expect(r1.stream.map((t) => t.text)).toEqual(["b", "a"]);

    // Poll 2 — incremental: only the new thought transfers; merged on top.
    apiGet.mockResolvedValueOnce(resp([thought(3, "c")], 3));
    const r2 = await queryFn();
    expect(apiGet).toHaveBeenLastCalledWith(
      "/api/thoughts?limit=250&since_seq=2",
    );
    expect(r2.stream.map((t) => t.text)).toEqual(["c", "b", "a"]);
    expect(r2.max_seq).toBe(3);
  });

  it("caps the merged stream at limit", async () => {
    renderHook(() => useThoughts({ limit: 3 }));
    const queryFn = capturedOptions?.queryFn as () => Promise<ThoughtsResponse>;

    apiGet.mockResolvedValueOnce(
      resp([thought(3, "c"), thought(2, "b"), thought(1, "a")], 3),
    );
    await queryFn();
    apiGet.mockResolvedValueOnce(
      resp([thought(5, "e"), thought(4, "d")], 5),
    );
    const r = await queryFn();
    expect(r.stream.map((t) => t.text)).toEqual(["e", "d", "c"]); // capped at 3
  });

  it("resets to a full fetch when max_seq goes backwards (restart)", async () => {
    renderHook(() => useThoughts({ limit: 250 }));
    const queryFn = capturedOptions?.queryFn as () => Promise<ThoughtsResponse>;

    apiGet.mockResolvedValueOnce(resp([thought(100, "old")], 100));
    await queryFn();

    // Backend restarted: trace reset, max_seq small again. The
    // incremental response signals it; the hook refetches fully.
    apiGet.mockResolvedValueOnce(resp([], 2)); // since_seq=100 → empty, max_seq 2
    apiGet.mockResolvedValueOnce(resp([thought(2, "fresh")], 2)); // full refetch
    const r = await queryFn();
    expect(apiGet).toHaveBeenLastCalledWith("/api/thoughts?limit=250");
    expect(r.stream.map((t) => t.text)).toEqual(["fresh"]);
    expect(r.max_seq).toBe(2);
  });
});
