/**
 * P.98 H — a trading session's date follows the PC's clock (P.87), rendered
 * from the session's 09:30 ET open instant. Expectations are derived with the
 * same Intl options so the test holds in any time zone.
 */
import { describe, expect, it } from "vitest";
import { fmtSessionDateLocal } from "./format";

const LOCAL = new Intl.DateTimeFormat("en-US", {
  weekday: "short",
  month: "short",
  day: "numeric",
});

describe("fmtSessionDateLocal", () => {
  it("renders the session date in the local zone", () => {
    const iso = "2026-09-10T13:30:00+00:00";
    expect(fmtSessionDateLocal(iso)).toBe(LOCAL.format(new Date(iso)));
  });

  it("reads a bare ISO as UTC, the storage convention", () => {
    expect(fmtSessionDateLocal("2026-09-10T13:30:00")).toBe(
      LOCAL.format(new Date("2026-09-10T13:30:00Z")),
    );
  });

  it("dashes missing or unreadable input", () => {
    expect(fmtSessionDateLocal(null)).toBe("—");
    expect(fmtSessionDateLocal(undefined)).toBe("—");
    expect(fmtSessionDateLocal("not a date")).toBe("—");
  });
});
