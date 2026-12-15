import { describe, expect, it } from "vitest";
import {
  exitReasonLabel,
  fmtMoney,
  fmtPct,
  fmtBps,
  fmtCount,
  fmtDuration,
  fmtPrice,
  fmtRegime,
  signClass,
} from "./format";

describe("fmtMoney", () => {
  it("renders + sign for positive", () => {
    expect(fmtMoney(123.456)).toBe("+$123.46");
  });
  it("renders - sign for negative", () => {
    expect(fmtMoney(-123.456)).toBe("-$123.46");
  });
  it("renders no sign for zero", () => {
    expect(fmtMoney(0)).toBe("$0.00");
  });
  it("renders em-dash for non-finite", () => {
    expect(fmtMoney(NaN)).toBe("—");
    expect(fmtMoney(undefined)).toBe("—");
    expect(fmtMoney(null)).toBe("—");
  });
});

describe("fmtPct", () => {
  it("renders + sign for positive", () => {
    expect(fmtPct(1.84)).toBe("+1.84%");
  });
  it("renders - sign for negative", () => {
    expect(fmtPct(-0.42)).toBe("-0.42%");
  });
  it("renders 0.00% for zero", () => {
    expect(fmtPct(0)).toBe("0.00%");
  });
  it("respects digits", () => {
    expect(fmtPct(1.234, 1)).toBe("+1.2%");
  });
});

describe("fmtBps", () => {
  it("renders + sign", () => {
    expect(fmtBps(15.5)).toBe("+15.5 bps");
  });
  it("renders 0", () => {
    expect(fmtBps(0)).toBe("0.0 bps");
  });
});

describe("fmtCount + fmtPrice", () => {
  it("counts use thousand separators", () => {
    expect(fmtCount(1234567)).toBe("1,234,567");
  });
  it("prices show 2 decimals", () => {
    expect(fmtPrice(195.5)).toBe("195.50");
  });
});

describe("fmtDuration", () => {
  it("seconds", () => {
    expect(fmtDuration(45)).toBe("45s");
  });
  it("minutes", () => {
    expect(fmtDuration(125)).toBe("2m 5s");
  });
  it("hours", () => {
    expect(fmtDuration(3725)).toBe("1h 2m");
  });
});

// P.78.C3 — UNKNOWN regime renders as a calm not-yet-computed state.
describe("fmtRegime", () => {
  it("maps UNKNOWN to 'Not yet classified' with known=false", () => {
    const r = fmtRegime("UNKNOWN");
    expect(r.label).toBe("Not yet classified");
    expect(r.known).toBe(false);
    expect(r.title).toMatch(/VIX/);
  });
  it("handles null like UNKNOWN", () => {
    const r = fmtRegime(null);
    expect(r.label).toBe("Not yet classified");
    expect(r.known).toBe(false);
  });
  it("passes a known regime through", () => {
    const r = fmtRegime("TREND");
    expect(r.label).toBe("TREND");
    expect(r.known).toBe(true);
  });
});

// P.78.C5 — plain-English exit reasons.
describe("exitReasonLabel", () => {
  it("null → 'no reason recorded'", () => {
    expect(exitReasonLabel(null)).toBe("no reason recorded");
    expect(exitReasonLabel(undefined)).toBe("no reason recorded");
  });
  it("maps known enums", () => {
    expect(exitReasonLabel("TARGET_HIT")).toBe("target hit");
  });
  it("keeps the _EST estimated-mark suffix visible", () => {
    expect(exitReasonLabel("STOP_ATR_EST")).toBe("stop hit (estimated mark)");
  });
  it("falls back to lowercased words for unknown enums", () => {
    expect(exitReasonLabel("FOO_BAR")).toBe("foo bar");
  });
});

describe("signClass", () => {
  it("strong positive", () => expect(signClass(1.5)).toBe("num-pos-strong"));
  it("weak positive", () => expect(signClass(0.4)).toBe("num-pos"));
  it("zero", () => expect(signClass(0)).toBe("num-neutral"));
  it("weak negative", () => expect(signClass(-0.4)).toBe("num-neg"));
  it("strong negative", () => expect(signClass(-1.5)).toBe("num-neg-strong"));
  it("non-finite", () => expect(signClass(null)).toBe("num-neutral"));
});

// ─────────────── P.87 — local time helpers + out-of-hours ───────────────
import {
  fmtDateTimeLocal,
  fmtTimeLocal,
  isOutsideMarketHours,
  outOfHoursNote,
} from "./format";

// Machine-independent expected value: whatever this machine's local
// clock says for the instant, in h23 HH:MM:SS.
function localHms(iso: string): string {
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

describe("fmtTimeLocal (P.87)", () => {
  it("renders the instant in the PC's local timezone", () => {
    expect(fmtTimeLocal("2026-08-10T19:55:00Z", { suffix: false })).toBe(
      localHms("2026-08-10T19:55:00Z"),
    );
  });
  it("treats legacy bare naive ISO as UTC (same instant as Z-suffixed)", () => {
    expect(fmtTimeLocal("2026-08-10T19:55:00", { suffix: false })).toBe(
      fmtTimeLocal("2026-08-10T19:55:00Z", { suffix: false }),
    );
  });
  it("default form carries a timezone label after the time", () => {
    const bare = localHms("2026-08-10T19:55:00Z");
    const labeled = fmtTimeLocal("2026-08-10T19:55:00Z");
    expect(labeled.startsWith(bare)).toBe(true);
    expect(labeled.length).toBeGreaterThan(bare.length);
  });
  it("renders em dash for null/invalid input", () => {
    expect(fmtTimeLocal(null)).toBe("—");
    expect(fmtTimeLocal(undefined)).toBe("—");
    expect(fmtTimeLocal("garbage")).toBe("—");
  });
  it("fmtDateTimeLocal includes the local date + time", () => {
    const d = new Date("2026-08-10T19:55:00Z");
    const pad = (n: number) => String(n).padStart(2, "0");
    const out = fmtDateTimeLocal("2026-08-10T19:55:00Z");
    expect(out).toContain(`${pad(d.getMonth() + 1)}/${pad(d.getDate())}`);
    expect(out).toContain(`${pad(d.getHours())}:${pad(d.getMinutes())}`);
  });
});

describe("isOutsideMarketHours (P.87 — ET-anchored, machine-independent)", () => {
  // 2026-08-10 is a Monday. 19:55Z == 15:55 ET (EDT).
  it("inside RTH → false", () => {
    expect(isOutsideMarketHours("2026-08-10T19:55:00Z")).toBe(false);
  });
  it("9:30 ET open boundary is inside", () => {
    expect(isOutsideMarketHours("2026-08-10T13:30:00Z")).toBe(false);
  });
  it("16:00 ET close boundary is inside; 16:01 is outside", () => {
    expect(isOutsideMarketHours("2026-08-10T20:00:00Z")).toBe(false);
    expect(isOutsideMarketHours("2026-08-10T20:01:00Z")).toBe(true);
  });
  it("pre-market is outside", () => {
    expect(isOutsideMarketHours("2026-08-10T13:29:00Z")).toBe(true);
  });
  it("weekend is outside", () => {
    // 2026-08-08 is a Saturday.
    expect(isOutsideMarketHours("2026-08-08T15:00:00Z")).toBe(true);
  });
  it("legacy bare naive ISO is treated as UTC", () => {
    expect(isOutsideMarketHours("2026-08-10T20:01:00")).toBe(true);
  });
  it("null/invalid → false (never flag what we can't parse)", () => {
    expect(isOutsideMarketHours(null)).toBe(false);
    expect(isOutsideMarketHours("garbage")).toBe(false);
  });
});

describe("outOfHoursNote (P.87)", () => {
  const afterClose = "2026-08-10T20:05:00Z"; // Monday 16:05 ET
  it("returns null for an in-hours stamp", () => {
    expect(outOfHoursNote("2026-08-10T19:55:00Z", "TIME_MAX_HOLD")).toBeNull();
  });
  it("max-hold exits get the time-limit bookkeeping explanation", () => {
    const note = outOfHoursNote(afterClose, "TIME_MAX_HOLD");
    expect(note).toMatch(/time limit/i);
    expect(note).toMatch(/not an\s+after-hours/i);
  });
  it("reconciler/repair stamps get the broker-sync explanation", () => {
    const note = outOfHoursNote(afterClose, "TARGET_REPAIRED");
    expect(note).toMatch(/broker/i);
    expect(note).toMatch(/sync/i);
  });
  it("unknown reasons get the generic bookkeeping explanation", () => {
    const note = outOfHoursNote(afterClose, null);
    expect(note).toMatch(/bookkeeping|record-sync/i);
  });
});
