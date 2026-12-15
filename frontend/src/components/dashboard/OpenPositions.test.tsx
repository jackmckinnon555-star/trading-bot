/**
 * P.98 C — the OPEN POSITIONS hold column.
 *
 * A MULTI_DAY strategy now keeps its REGISTERED horizon (up to the 35-day
 * platform ceiling) instead of the flat 7-day cap. The operator has to be
 * able to SEE that on the position itself: how much of the horizon is left,
 * and — when the platform cap rather than the strategy's design set it — an
 * amber CAPPED pill.
 *
 * The honesty pin: a row that carries no deadline renders an em-dash, and a
 * row whose truncation is UNKNOWN (`hold_truncated: null`) is never pilled
 * as capped.
 */
import { describe, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";

import { OpenPositions } from "./OpenPositions";
import type { Trade } from "../../types/api";

const DAY = 86_400;
const HOUR = 3600;

const rows: Trade[] = [];

vi.mock("../../lib/hooks/useTrades", () => ({
  useTrades: () => ({
    data: rows,
    error: null,
    isLoading: false,
    isFetching: false,
    refetch: () => {},
  }),
}));

function mkTrade(over: Partial<Trade>): Trade {
  return {
    id: 1,
    symbol: "AAPL",
    side: "BUY",
    entry_time: "2026-09-01T14:30:00+00:00",
    entry_price: 100,
    exit_time: null,
    exit_price: null,
    qty: 10,
    pnl: 12.5,
    pnl_pct: 1.2,
    reason: null,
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
    status: "OPEN",
    ...over,
  };
}

/** A deadline `seconds` from now, with a small cushion so the rendered span
 *  can't tick down a unit while the test runs. */
function deadlineIn(seconds: number): string {
  return new Date(Date.now() + (seconds + 30) * 1000).toISOString();
}

function mountWith(trades: Trade[]) {
  rows.length = 0;
  rows.push(...trades);
  return render(<OpenPositions />);
}

describe("OpenPositions · P.98 C hold column", () => {
  it("shows the remaining hold against the horizon it was opened with", () => {
    mountWith([
      mkTrade({
        id: 1,
        hold_deadline: deadlineIn(12 * DAY + 3 * HOUR),
        max_hold_seconds: 30 * DAY,
        hold_truncated: false,
      }),
    ]);
    expect(screen.getByText(/hold: 12d 3h left of 30d/)).toBeTruthy();
    expect(screen.queryByTestId("hold-capped-pill")).toBeNull();
  });

  it("pills a truncated hold amber — the platform cap set the horizon", () => {
    mountWith([
      mkTrade({
        id: 2,
        hold_deadline: deadlineIn(6 * DAY),
        max_hold_seconds: 7 * DAY,
        hold_truncated: true,
      }),
    ]);
    expect(screen.getByText(/hold: 6d left of 7d/)).toBeTruthy();
    expect(screen.getByTestId("hold-capped-pill")).toBeTruthy();
    expect(screen.getByText("CAPPED")).toBeTruthy();
  });

  it("never pills CAPPED when truncation is unknown (null, not false)", () => {
    mountWith([
      mkTrade({
        id: 3,
        hold_deadline: deadlineIn(2 * HOUR),
        max_hold_seconds: 4 * HOUR,
        hold_truncated: null,
      }),
    ]);
    expect(screen.getByText(/hold: 2h left of 4h/)).toBeTruthy();
    expect(screen.queryByTestId("hold-capped-pill")).toBeNull();
  });

  it("renders an em-dash for a row with no hold deadline (e.g. BASELINE)", () => {
    mountWith([
      mkTrade({
        id: 4,
        source: "BASELINE",
        hold_deadline: null,
        max_hold_seconds: null,
        hold_truncated: null,
      }),
    ]);
    expect(screen.getByTestId("hold-cell").textContent).toBe("—");
    expect(screen.queryByText(/left of/)).toBeNull();
  });

  // C15 — PositionRow is memoised, and an OPEN row's JSON never changes
  // between polls (structural sharing hands back the SAME object), so a label
  // computed from the wall clock inside the row froze at first render and
  // never reached "past due". The countdown must advance on its own clock.
  it("the countdown advances between polls and reaches 'past due'", () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date("2026-09-10T14:00:00Z"));
      const { rerender } = mountWith([
        mkTrade({
          id: 6,
          hold_deadline: "2026-09-10T14:02:00Z",
          max_hold_seconds: 4 * HOUR,
          hold_truncated: false,
        }),
      ]);
      expect(screen.getByText("hold: 2m left of 4h")).toBeTruthy();

      // One minute on; the 3 s poll re-renders with the same row object.
      act(() => {
        vi.advanceTimersByTime(60_000);
      });
      rerender(<OpenPositions />);
      expect(screen.getByText("hold: 1m left of 4h")).toBeTruthy();

      // Past the deadline — the max-hold sweep is now pending.
      act(() => {
        vi.advanceTimersByTime(2 * 60_000);
      });
      rerender(<OpenPositions />);
      expect(screen.getByText("hold: past due of 4h")).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps the existing columns intact (additive change)", () => {
    mountWith([
      mkTrade({ id: 5, stop_price: 98, target_price: 104, pnl: 12.5 }),
    ]);
    expect(screen.getByText("HOLD")).toBeTruthy();
    expect(screen.getByText("AAPL")).toBeTruthy();
    expect(screen.getByText("98.00")).toBeTruthy();
    expect(screen.getByText("104.00")).toBeTruthy();
    expect(screen.getByText("+$12.50")).toBeTruthy();
  });
});
