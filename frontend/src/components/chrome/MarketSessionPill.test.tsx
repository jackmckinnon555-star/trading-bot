/**
 * P.37 §B5 — MarketSessionPill tests.
 *
 * Pure-function tests of `classifySession` exercise each branch
 * (weekend, holiday, pre-market, RTH, after-hours, closed) without
 * timer mocking.
 */
import { describe, expect, it } from "vitest";
import { classifySession } from "./MarketSessionPill";


/**
 * Build a Date that, when read in America/New_York, has the given
 * year/month/day/hour/minute. We do this by guessing a UTC timestamp
 * and adjusting until ET reads back the requested clock time.
 */
function etDate(
  year: number,
  month: number,
  day: number,
  hour: number,
  minute = 0,
): Date {
  // ET is UTC-4 (EDT) or UTC-5 (EST). Try both and pick the one that
  // produces the requested local time. This avoids leaning on a
  // host-side TZ library.
  for (const offset of [4, 5]) {
    const candidate = new Date(
      Date.UTC(year, month - 1, day, hour + offset, minute, 0),
    );
    const fmt = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
    const parts = Object.fromEntries(
      fmt.formatToParts(candidate).map((p) => [p.type, p.value]),
    );
    if (
      Number(parts.year) === year &&
      Number(parts.month) === month &&
      Number(parts.day) === day &&
      Number(parts.hour) === hour &&
      Number(parts.minute) === minute
    ) {
      return candidate;
    }
  }
  // Fallback (shouldn't happen for valid inputs).
  return new Date(Date.UTC(year, month - 1, day, hour + 4, minute, 0));
}


describe("classifySession", () => {
  it("Tuesday 10:00 ET → RTH", () => {
    // Apr 28 2026 is a Tuesday.
    const d = etDate(2026, 4, 28, 10, 0);
    expect(classifySession(d).session).toBe("RTH");
  });

  it("Tuesday 06:00 ET → PRE-MARKET", () => {
    const d = etDate(2026, 4, 28, 6, 0);
    expect(classifySession(d).session).toBe("PRE-MARKET");
  });

  it("Tuesday 18:00 ET → AFTER-HOURS", () => {
    const d = etDate(2026, 4, 28, 18, 0);
    expect(classifySession(d).session).toBe("AFTER-HOURS");
  });

  it("Tuesday 22:00 ET → CLOSED", () => {
    const d = etDate(2026, 4, 28, 22, 0);
    expect(classifySession(d).session).toBe("CLOSED");
  });

  it("Saturday at 11:00 ET → CLOSED regardless of time", () => {
    // May 2 2026 is a Saturday.
    const d = etDate(2026, 5, 2, 11, 0);
    expect(classifySession(d).session).toBe("CLOSED");
  });

  it("New Year's Day 2026 (Thu, holiday) at 10:00 ET → CLOSED", () => {
    const d = etDate(2026, 1, 1, 10, 0);
    expect(classifySession(d).session).toBe("CLOSED");
  });

  it("Boundary: 09:30 ET sharp → RTH", () => {
    const d = etDate(2026, 4, 28, 9, 30);
    expect(classifySession(d).session).toBe("RTH");
  });

  it("Boundary: 16:00 ET sharp → AFTER-HOURS", () => {
    const d = etDate(2026, 4, 28, 16, 0);
    expect(classifySession(d).session).toBe("AFTER-HOURS");
  });
});
