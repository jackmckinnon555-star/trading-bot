/**
 * P.45.H — chart data guards.
 *
 * Lightweight-Charts asserts `data must be asc ordered by time` on any
 * duplicate or out-of-order point; the dashboard ErrorBoundary then
 * escalates that into a full-page "RENDER ERROR". Two trades exiting in
 * the same wall-clock second produce a duplicate integer timestamp —
 * which is exactly the crash the visual audit reproduced. These tests
 * lock in the dedupe/sort guards that prevent it.
 */
import { describe, expect, it } from "vitest";
import { dedupeByTime, sortByTime } from "./chartData";

describe("dedupeByTime", () => {
  it("collapses duplicate timestamps, keeping the last value", () => {
    const rows = [
      { time: 100, value: 1 },
      { time: 200, value: 2 },
      { time: 200, value: 3 }, // same second — last wins
      { time: 300, value: 4 },
    ];
    expect(dedupeByTime(rows)).toEqual([
      { time: 100, value: 1 },
      { time: 200, value: 3 },
      { time: 300, value: 4 },
    ]);
  });

  it("sorts out-of-order input ascending", () => {
    const rows = [
      { time: 300, value: 3 },
      { time: 100, value: 1 },
      { time: 200, value: 2 },
    ];
    expect(dedupeByTime(rows).map((r) => r.time)).toEqual([100, 200, 300]);
  });

  it("produces a strictly-ascending unique sequence", () => {
    const rows = [
      { time: 5, value: 0 },
      { time: 5, value: 0 },
      { time: 3, value: 0 },
      { time: 5, value: 0 },
      { time: 3, value: 0 },
    ];
    const out = dedupeByTime(rows);
    for (let i = 1; i < out.length; i++) {
      expect(out[i]!.time).toBeGreaterThan(out[i - 1]!.time);
    }
    expect(out.map((r) => r.time)).toEqual([3, 5]);
  });

  it("handles empty + single-element input", () => {
    expect(dedupeByTime([])).toEqual([]);
    expect(dedupeByTime([{ time: 1, value: 9 }])).toEqual([
      { time: 1, value: 9 },
    ]);
  });

  it("does not mutate the input array", () => {
    const rows = [
      { time: 2, value: 0 },
      { time: 1, value: 0 },
    ];
    dedupeByTime(rows);
    expect(rows.map((r) => r.time)).toEqual([2, 1]);
  });
});

describe("sortByTime", () => {
  it("sorts markers ascending but keeps duplicate-time markers", () => {
    const markers = [
      { time: 300, kind: "SELL" },
      { time: 100, kind: "BUY" },
      { time: 100, kind: "SELL" }, // a BUY + SELL on the same bar is valid
    ];
    const out = sortByTime(markers);
    expect(out.map((m) => m.time)).toEqual([100, 100, 300]);
    expect(out.length).toBe(3);
  });
});
