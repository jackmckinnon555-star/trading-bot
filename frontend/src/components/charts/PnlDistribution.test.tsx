import { describe, it, expect } from "vitest";
import { buildBuckets } from "./PnlDistribution";

describe("PnlDistribution buildBuckets (P.79 F11)", () => {
  it("includes the single largest trade in the last bin (was silently dropped)", () => {
    // pnls span [-10, 10], 2 bins → step 10.
    //   bin 0 = [-10, 0): -10, -5   → losses 2
    //   bin 1 = [0, 10]:  5, 10     → wins 2  (10 == max, MUST be counted)
    const buckets = buildBuckets([-10, -5, 5, 10], 2);
    expect(buckets).toHaveLength(2);
    const totalCounted = buckets.reduce((n, b) => n + b.wins + b.losses, 0);
    expect(totalCounted).toBe(4); // every trade lands in a bucket
    expect(buckets[1]?.wins).toBe(2); // the max (10) is in the last bin
  });

  it("empty input → empty output", () => {
    expect(buildBuckets([], 24)).toEqual([]);
  });
});
