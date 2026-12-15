/**
 * P.98 C — the hold-span formatters behind "hold: 12d 3h left of 30d".
 *
 * `fmtDuration` tops out at hours, which is unreadable for the multi-day
 * horizons the platform now honors (QUALITY 30 d, CROSS_ASSET 35 d). These
 * two are day-aware, and both return null/em-dash rather than a zero when
 * the inputs aren't there — a missing horizon is not "0 left".
 */
import { describe, expect, it } from "vitest";

import { fmtHoldSpan, holdRemainingLabel } from "./format";

const HOUR = 3600;
const DAY = 86_400;

describe("fmtHoldSpan", () => {
  it("renders days + hours for multi-day horizons", () => {
    expect(fmtHoldSpan(30 * DAY)).toBe("30d");
    expect(fmtHoldSpan(35 * DAY)).toBe("35d");
    expect(fmtHoldSpan(12 * DAY + 3 * HOUR)).toBe("12d 3h");
    expect(fmtHoldSpan(12 * DAY + 3 * HOUR + 59 * 60)).toBe("12d 3h");
  });

  it("falls back to hours then minutes for intraday horizons", () => {
    expect(fmtHoldSpan(4 * HOUR)).toBe("4h");
    expect(fmtHoldSpan(2 * HOUR + 30 * 60)).toBe("2h 30m");
    expect(fmtHoldSpan(45 * 60)).toBe("45m");
    expect(fmtHoldSpan(0)).toBe("0m");
  });

  it("renders an em-dash for missing / non-finite values", () => {
    expect(fmtHoldSpan(null)).toBe("—");
    expect(fmtHoldSpan(undefined)).toBe("—");
    expect(fmtHoldSpan(Number.NaN)).toBe("—");
  });
});

describe("holdRemainingLabel", () => {
  const now = new Date("2026-09-10T15:00:00Z");

  it("reads '<remaining> left of <horizon>'", () => {
    const deadline = new Date(
      now.getTime() + (12 * DAY + 3 * HOUR) * 1000,
    ).toISOString();
    expect(holdRemainingLabel(deadline, 30 * DAY, now)).toBe(
      "12d 3h left of 30d",
    );
  });

  it("parses a bare naive-UTC deadline as UTC, not local time", () => {
    // 6 hours out; a local-time misread would shift this by the TZ offset.
    expect(holdRemainingLabel("2026-09-10T21:00:00", 12 * HOUR, now)).toBe(
      "6h left of 12h",
    );
  });

  it("says 'past due' once the deadline has passed (never a negative span)", () => {
    expect(holdRemainingLabel("2026-09-09T15:00:00Z", 30 * DAY, now)).toBe(
      "past due of 30d",
    );
  });

  it("drops the 'of <horizon>' half when the horizon is unknown", () => {
    expect(holdRemainingLabel("2026-09-11T15:00:00Z", null, now)).toBe(
      "1d left",
    );
  });

  it("returns null (render nothing) with no deadline — never a zero", () => {
    expect(holdRemainingLabel(null, 30 * DAY, now)).toBeNull();
    expect(holdRemainingLabel(undefined, 30 * DAY, now)).toBeNull();
    expect(holdRemainingLabel("not-a-date", 30 * DAY, now)).toBeNull();
  });
});
