/**
 * P.101 E — TechnicalContextPanel tests.
 *
 * Insufficient history renders an em dash plus what the figure still needs
 * (never a zero), the API disclaimer is always visible, and no_data shows
 * the API's reason.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { TechnicalContext } from "../../types/p101";

let ctx: TechnicalContext | undefined;

vi.mock("../../lib/hooks/useP101", () => ({
  useTechnicalContext: () => ({ data: ctx, error: null, isLoading: false }),
}));

import { TechnicalContextPanel } from "./TechnicalContextPanel";

const DISCLAIMER =
  "Descriptive only — what the price has done. Not a signal, forecast or recommendation, and nothing here feeds the trading engine.";

function okContext(): TechnicalContext {
  return {
    status: "ok",
    symbol: "AAPL",
    as_of: "2026-09-14T13:00:00+00:00",
    daily_source: "cache",
    n_daily: 120,
    price: {
      last_close: 210.5,
      last_close_date: "2026-09-11",
      intraday_last: null,
      intraday_ts: null,
    },
    trend: {
      sma50: { value: 200.25, n: 50, n_available: 120, insufficient: false, close_vs_pct: 5.12 },
      sma200: { value: null, n: 200, n_available: 120, insufficient: true, close_vs_pct: null },
    },
    momentum: {
      rsi2: { value: 88.4, period: 2, insufficient: false },
      rsi14: { value: 61.2, period: 14, insufficient: false },
    },
    volatility: {
      atr14: { value: 3.21, pct_of_close: 1.52, method: "wilder", insufficient: false },
    },
    range: {
      donchian20: { n: 20, insufficient: false, high: 215, low: 195, position_pct: 77.5 },
      high_52w: { insufficient: false, value: 220, n_sessions: 120, full_year: false, pct_below: 4.32 },
    },
    volume: {
      relative_volume: {
        value: null,
        basis: "Today's volume so far vs the average at the same time of day",
        n_prior_sessions: 0,
        insufficient: true,
      },
    },
    session_vwap: { value: null, n_bars: 0, price_vs_pct: null, insufficient: true },
    regime: { label: null, note: "No current regime reading." },
    levels: [
      { label: "120-session high", price: 220, n: 120 },
      { label: "SMA 50", price: 200.25, n: 50 },
    ],
    disclaimer: DISCLAIMER,
  };
}

describe("TechnicalContextPanel", () => {
  it("renders an insufficient SMA 200 as a dash with what it needs", () => {
    ctx = okContext();
    render(<TechnicalContextPanel symbol="AAPL" />);
    expect(screen.getByText("TECHNICAL CONTEXT · AAPL")).toBeTruthy();
    expect(screen.getByText("— needs 200 sessions, have 120")).toBeTruthy();
    expect(screen.getByText(/vs SMA 50 \(50 sessions\)/)).toBeTruthy();
    expect(screen.getByText(/\+5\.1%/)).toBeTruthy();
    expect(screen.getByText(/below the 120-session high/)).toBeTruthy();
    expect(screen.getByText("Daily bars: 120 sessions from cache")).toBeTruthy();
  });

  it("says above the high / range instead of a negative distance (P.101 review S8)", () => {
    const c = okContext();
    ctx = {
      ...c,
      range: {
        donchian20: { n: 20, insufficient: false, high: 215, low: 195, position_pct: 112.5 },
        high_52w: { insufficient: false, value: 220, n_sessions: 120, full_year: false, pct_below: -1.2 },
      },
    } as TechnicalContext;
    render(<TechnicalContextPanel symbol="AAPL" />);
    expect(screen.getByText(/1\.2% above the 120-session high/)).toBeTruthy();
    expect(screen.getByText(/above the 20-day high/)).toBeTruthy();
    expect(screen.queryByText(/-1\.2% below/)).toBeNull();
  });

  it("always shows the disclaimer", () => {
    ctx = okContext();
    render(<TechnicalContextPanel symbol="AAPL" compact />);
    expect(screen.getByText(DISCLAIMER)).toBeTruthy();
    // compact mode drops the Panel chrome
    expect(screen.queryByText("TECHNICAL CONTEXT · AAPL")).toBeNull();
  });

  it("shows the API reason when there is no data", () => {
    ctx = {
      status: "no_data",
      symbol: "ZZZZ",
      daily_source: "none",
      reason: "No daily price history is available for this symbol.",
      disclaimer: DISCLAIMER,
    };
    render(<TechnicalContextPanel symbol="ZZZZ" />);
    expect(
      screen.getByText("No daily price history is available for this symbol."),
    ).toBeTruthy();
    expect(screen.getByText(DISCLAIMER)).toBeTruthy();
  });
});
