/**
 * RiskLimits + LiveLimitsEditor (P.91 Batch 6).
 *
 * The panel now has two halves that must stay visibly different: the LIVE
 * caps at the top are LIVE and EDITABLE (what the engine will enforce on the
 * next real-money order), while the breaker ladder below is documentation of
 * compiled-in behaviour. These tests pin the properties that keep that
 * distinction honest:
 *   - the dollar figures are a snapshot of the percentages at the equity the
 *     broker just reported, and vanish (with an explanation) when no live
 *     account is readable — never rendered against a guessed equity,
 *   - out-of-bounds edits are refused client-side with the real bound, and
 *     the write is not attempted,
 *   - revoking `allow_shorts` reports the strategies the backend stood down.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

import type { LiveLimitsResponse } from "../../types/liveLimits";

let data: LiveLimitsResponse | undefined;
let isError = false;
const saveMock = vi.fn();

vi.mock("../../lib/hooks/useLiveLimits", () => ({
  useLiveLimits: () => ({ data, isError, error: new Error("not wired") }),
  useSetLiveLimits: () => ({ mutateAsync: saveMock, isPending: false }),
}));

import { RiskLimits } from "./RiskLimits";

function base(over: Partial<LiveLimitsResponse> = {}): LiveLimitsResponse {
  return {
    status: "ok",
    limits: {
      max_position_pct: 0.05,
      max_daily_risk_pct: 0.01,
      max_risk_pct_per_trade: 0.01,
      max_concurrent_positions: 3,
      max_trades_per_day: 10,
      max_qty_per_trade: 1000,
      max_position_value_abs: null,
      max_daily_dollar_risk_abs: null,
      allow_shorts: false,
      pdt_rule_active: true,
    },
    bounds: {
      max_position_pct: [0, 0.25],
      max_daily_risk_pct: [0, 0.05],
      max_risk_pct_per_trade: [0, 0.05],
      max_concurrent_positions: [1, 10],
      max_trades_per_day: [1, 50],
      max_qty_per_trade: [1, 100000],
    },
    equity: 20_000,
    dollars_at_equity: {
      equity: 20_000,
      max_position_value: 1000,
      max_daily_dollar_risk: 200,
    },
    note: "",
    ...over,
  };
}

beforeEach(() => {
  data = base();
  isError = false;
  saveMock.mockReset();
  saveMock.mockResolvedValue(base());
});

describe("RiskLimits · LIVE caps", () => {
  it("shows the percentage caps and what they mean in dollars right now", () => {
    render(<RiskLimits />);
    expect(screen.getByLabelText("Max position")).toHaveProperty("value", "5");
    expect(screen.getByLabelText("Max daily risk")).toHaveProperty("value", "1");
    const text = document.body.textContent ?? "";
    expect(text).toContain("max position $1,000.00");
    expect(text).toContain("max daily risk $200.00");
  });

  it("says the dollar values are unknown rather than guessing an equity", () => {
    data = base({ equity: null, dollars_at_equity: null });
    render(<RiskLimits />);
    expect(
      screen.getByText(/No live account equity readable right now/i),
    ).toBeTruthy();
    expect(document.body.textContent).not.toContain("max position $");
  });

  it("refuses an out-of-bounds edit with the real bound, and does not save", () => {
    render(<RiskLimits />);
    fireEvent.change(screen.getByLabelText("Max position"), {
      target: { value: "40" }, // 40% — well past the 25% ceiling
    });
    expect(
      screen.getByText(/Max position must be between 0.00% and 25.00%/i),
    ).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: /Save limits/i }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    expect(saveMock).not.toHaveBeenCalled();
  });

  it("sends only the changed fields, converting percents back to fractions", async () => {
    render(<RiskLimits />);
    fireEvent.change(screen.getByLabelText("Max position"), {
      target: { value: "3" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save limits/i }));
    await waitFor(() => expect(saveMock).toHaveBeenCalled());
    expect(saveMock).toHaveBeenCalledWith({ max_position_pct: 0.03 });
  });

  it("warns that turning shorting off stands armed strategies down, and reports which", async () => {
    render(<RiskLimits />);
    // long-only today, so the row explains the current posture
    expect(screen.getByText(/LIVE is long-only/i)).toBeTruthy();

    data = base({ limits: { ...base().limits, allow_shorts: true } });
    saveMock.mockResolvedValue({
      ...base(),
      stood_down: ["PAIRS_STAT_ARB"],
    } as unknown as LiveLimitsResponse);
    render(<RiskLimits />);
    const toggles = screen.getAllByRole("button", { name: /^(ON|OFF)$/ });
    fireEvent.click(toggles[0]!);
    await waitFor(() =>
      expect(
        screen.getByText(/stood down: PAIRS_STAT_ARB/i),
      ).toBeTruthy(),
    );
  });

  it("keeps the compiled-in breaker ladder clearly separate from the editable caps", () => {
    render(<RiskLimits />);
    expect(screen.getByText(/Risk limits · DailyLossBreaker/i)).toBeTruthy();
    expect(
      screen.getByText(/change only with a new build or an .env override/i),
    ).toBeTruthy();
  });

  it("does not pretend the caps are editable when the engine is not wired", () => {
    data = undefined;
    isError = true;
    render(<RiskLimits />);
    expect(screen.getByText(/Not available/i)).toBeTruthy();
    expect(screen.queryByLabelText("Max position")).toBeNull();
  });
});
