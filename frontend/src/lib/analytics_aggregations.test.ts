/**
 * P.78.A5 — unit tests for the pure Trade[] reducers that feed the
 * Analytics page charts. All expected values are hand-computed in the
 * comments next to each assertion.
 */
import { describe, expect, it } from "vitest";
import type { Trade } from "../types/api";
import {
  closedTradePnls,
  durationVsPnl,
  parseTradeTime,
  perfByTag,
  pnlByHour,
  pnlByRegime,
  pnlHistogram,
} from "./analytics_aggregations";

/** Minimal CLOSED trade with overridable fields. */
function trade(overrides: Partial<Trade>): Trade {
  return {
    id: 1,
    symbol: "AAPL",
    side: "BUY",
    entry_time: "2026-07-01T14:00:00",
    entry_price: 100,
    exit_time: "2026-07-01T14:30:00",
    exit_price: 101,
    qty: 10,
    pnl: 10,
    pnl_pct: 1,
    reason: "TARGET_HIT",
    signal_score: null,
    signal_tags: null,
    regime: null,
    price_tier: null,
    atr_stop_mult: null,
    atr_target_mult: null,
    max_hold_seconds: null,
    stop_price: null,
    target_price: null,
    slippage_bps: null,
    status: "CLOSED",
    ...overrides,
  };
}

describe("parseTradeTime", () => {
  it("treats zone-less ISO strings as UTC (backend stores naive UTC)", () => {
    // Naive "2026-07-01T14:00:00" must equal the same instant with "Z".
    expect(parseTradeTime("2026-07-01T14:00:00")).toBe(
      Date.parse("2026-07-01T14:00:00Z"),
    );
  });

  it("leaves explicit offsets alone", () => {
    // 10:00 -04:00 == 14:00 UTC.
    expect(parseTradeTime("2026-07-01T10:00:00-04:00")).toBe(
      Date.parse("2026-07-01T14:00:00Z"),
    );
  });
});

describe("closedTradePnls", () => {
  it("returns pnl values, skipping null-pnl rows", () => {
    const pnls = closedTradePnls([
      trade({ pnl: 25 }),
      trade({ pnl: null }), // skipped — no realized pnl
      trade({ pnl: -10 }),
    ]);
    expect(pnls).toEqual([25, -10]);
  });

  it("empty input → empty output", () => {
    expect(closedTradePnls([])).toEqual([]);
  });
});

describe("pnlHistogram", () => {
  it("buckets wins/losses with the max value included in the last bin", () => {
    // pnls = [-10, -5, 5, 10], binCount = 2:
    //   min = -10, max = 10, span = 20, step = 10
    //   bin 0 = [-10, 0): -10, -5   → losses 2, wins 0
    //   bin 1 = [0, 10]:  5, 10     → wins 2   (10 included — closed edge)
    const buckets = pnlHistogram(
      [trade({ pnl: -10 }), trade({ pnl: -5 }), trade({ pnl: 5 }), trade({ pnl: 10 })],
      2,
    );
    expect(buckets).toEqual([
      { bin: -10, label: "-10", wins: 0, losses: 2 },
      { bin: 0, label: "0", wins: 2, losses: 0 },
    ]);
  });

  it("skips null-pnl rows and counts 0 as a win (matches the chart)", () => {
    // pnls = [0, 4] (null skipped), binCount = 2: min 0, max 4, step 2.
    //   bin 0 = [0, 2): 0 → wins 1;  bin 1 = [2, 4]: 4 → wins 1.
    const buckets = pnlHistogram(
      [trade({ pnl: 0 }), trade({ pnl: null }), trade({ pnl: 4 })],
      2,
    );
    expect(buckets).toEqual([
      { bin: 0, label: "0", wins: 1, losses: 0 },
      { bin: 2, label: "2", wins: 1, losses: 0 },
    ]);
  });

  it("empty input → empty output", () => {
    expect(pnlHistogram([])).toEqual([]);
    expect(pnlHistogram([trade({ pnl: null })])).toEqual([]);
  });
});

describe("perfByTag", () => {
  it("aggregates pnl/count/win-rate per tag, sorted by pnl desc", () => {
    const rows = perfByTag([
      // Contributes +100 to BOTH of its tags.
      trade({ pnl: 100, signal_tags: ["strat:ORB_BREAKOUT", "High Vol"] }),
      trade({ pnl: -40, signal_tags: ["strat:ORB_BREAKOUT"] }),
      trade({ pnl: 50, signal_tags: null }), // no tags — skipped
      trade({ pnl: null, signal_tags: ["High Vol"] }), // null pnl — skipped
    ]);
    // High Vol:          pnl 100, trades 1, wins 1 → win_rate 1
    // strat:ORB_BREAKOUT: pnl 100 - 40 = 60, trades 2, wins 1 → win_rate 0.5
    expect(rows).toEqual([
      { tag: "High Vol", pnl: 100, trades: 1, win_rate: 1 },
      { tag: "strat:ORB_BREAKOUT", pnl: 60, trades: 2, win_rate: 0.5 },
    ]);
  });

  it("empty input → empty output", () => {
    expect(perfByTag([])).toEqual([]);
  });
});

describe("durationVsPnl", () => {
  it("computes hold minutes from entry→exit and keeps the exit reason", () => {
    const pts = durationVsPnl([
      // 14:00 → 14:30 UTC = 30 minutes.
      trade({
        entry_time: "2026-07-01T14:00:00",
        exit_time: "2026-07-01T14:30:00",
        pnl: 25,
        reason: "TARGET_HIT",
      }),
      // Mixed zone markers still measure the same instants: 90 minutes.
      trade({
        entry_time: "2026-07-01T14:00:00Z",
        exit_time: "2026-07-01T15:30:00",
        pnl: -12,
        reason: null, // falls back to "UNKNOWN"
      }),
      trade({ exit_time: null, pnl: 5 }), // no exit — skipped
      trade({ pnl: null }), // no pnl — skipped
    ]);
    expect(pts).toEqual([
      { duration_min: 30, pnl: 25, reason: "TARGET_HIT" },
      { duration_min: 90, pnl: -12, reason: "UNKNOWN" },
    ]);
  });

  it("empty input → empty output", () => {
    expect(durationVsPnl([])).toEqual([]);
  });
});

describe("pnlByRegime", () => {
  it("groups by raw regime key, null → UNKNOWN, sorted by pnl desc", () => {
    const rows = pnlByRegime([
      trade({ pnl: 10, regime: "CHOPPY" }),
      trade({ pnl: -5, regime: "CHOPPY" }),
      trade({ pnl: 7, regime: null }), // buckets under raw "UNKNOWN"
      trade({ pnl: null, regime: "RISK_OFF" }), // null pnl — skipped
    ]);
    // UNKNOWN: pnl 7, trades 1, wins 1 → win_rate 1
    // CHOPPY:  pnl 10 - 5 = 5, trades 2, wins 1 → win_rate 0.5
    // RISK_OFF never appears (its only row had null pnl).
    expect(rows).toEqual([
      { regime: "UNKNOWN", pnl: 7, trades: 1, win_rate: 1 },
      { regime: "CHOPPY", pnl: 5, trades: 2, win_rate: 0.5 },
    ]);
  });

  it("empty input → empty output", () => {
    expect(pnlByRegime([])).toEqual([]);
  });
});

describe("pnlByHour", () => {
  it("buckets by ET entry hour (DST-correct), sorted ascending", () => {
    const rows = pnlByHour([
      // July (EDT, UTC-4): 14:05 UTC → 10:05 ET → "10:00".
      trade({ entry_time: "2026-07-01T14:05:00", pnl: 10 }),
      // Explicit Z, same ET hour: 14:55 UTC → 10:55 ET → "10:00".
      trade({ entry_time: "2026-07-01T14:55:00Z", pnl: -4 }),
      // January (EST, UTC-5): 14:05 UTC → 09:05 ET → "09:00".
      trade({ entry_time: "2026-01-15T14:05:00", pnl: 6 }),
      trade({ entry_time: "2026-07-01T14:10:00", pnl: null }), // skipped
    ]);
    // "09:00": pnl 6, trades 1
    // "10:00": pnl 10 - 4 = 6, trades 2
    expect(rows).toEqual([
      { hour: "09:00", pnl: 6, trades: 1 },
      { hour: "10:00", pnl: 6, trades: 2 },
    ]);
  });

  it("empty input → empty output", () => {
    expect(pnlByHour([])).toEqual([]);
  });
});
