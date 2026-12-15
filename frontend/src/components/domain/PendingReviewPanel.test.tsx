/**
 * P.72.R — remainingSeconds() must treat the backend's TIMEZONE-NAIVE
 * UTC `decision_window_until` as UTC, not local time.
 *
 * The backend strips tzinfo (`_strip_tz`) and serializes with
 * `.isoformat()` — no trailing 'Z'. JS `Date.parse` reads a no-offset
 * date-time as LOCAL time, so before the fix every pending HITL row
 * rendered as already-expired for operators east of UTC (Approve/Reject
 * permanently disabled) and stayed actionable too long west of UTC.
 */
import { describe, expect, it } from "vitest";

import { remainingSeconds } from "./PendingReviewPanel";

// Calls happen a few ms apart, so Math.floor can differ by 1s at a
// second boundary — compare with ±1s tolerance.
const closeTo = (a: number, b: number, tol = 1) =>
  expect(Math.abs(a - b)).toBeLessThanOrEqual(tol);

describe("remainingSeconds (P.72.R naive-UTC parse)", () => {
  it("treats a bare (naive) timestamp as UTC — same as the explicit-Z form", () => {
    const naive = "2030-07-03T16:00:00";
    closeTo(remainingSeconds(naive), remainingSeconds(naive + "Z"));
  });

  it("handles the microseconds .isoformat() form", () => {
    closeTo(
      remainingSeconds("2030-07-03T16:00:00.123456"),
      remainingSeconds("2030-07-03T16:00:00Z"),
    );
  });

  it("leaves an explicit offset untouched", () => {
    closeTo(
      remainingSeconds("2030-07-03T16:00:00+00:00"),
      remainingSeconds("2030-07-03T16:00:00Z"),
    );
    // A -07:00 wall clock is 7h LATER than the same wall clock at UTC.
    const diff =
      remainingSeconds("2030-07-03T16:00:00-07:00") -
      remainingSeconds("2030-07-03T16:00:00Z");
    closeTo(diff, 7 * 3600);
  });

  it("a window 10 minutes out (naive UTC) is NOT expired in any local timezone", () => {
    // This is the exact operator-facing bug: a fresh 15-min window read
    // as negative-remaining east of UTC. Build "now + 10min" in UTC and
    // strip the Z to mimic the backend wire format.
    const naive = new Date(Date.now() + 600_000)
      .toISOString()
      .replace("Z", "");
    const r = remainingSeconds(naive);
    expect(r).toBeGreaterThan(590);
    expect(r).toBeLessThanOrEqual(600);
  });

  it("returns 0 for empty or unparseable input", () => {
    expect(remainingSeconds("")).toBe(0);
    expect(remainingSeconds("not-a-date")).toBe(0);
  });
});
