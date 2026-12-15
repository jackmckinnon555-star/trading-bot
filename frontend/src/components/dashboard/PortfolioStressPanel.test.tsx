/**
 * P.101 F — PortfolioStressPanel tests.
 *
 * The headline shows the estimate and its share of equity, positions with no
 * usable beta are listed as outside the estimate with their reason, every
 * observation carries a "not an order" pill, and a replay with no qualifying
 * decline shows the API's note.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { PortfolioStress } from "../../types/p101";

let stress: PortfolioStress | undefined;

vi.mock("../../lib/hooks/useP101", () => ({
  usePortfolioStress: () => ({ data: stress, error: null, isLoading: false }),
}));

import { PortfolioStressPanel, tierVariant } from "./PortfolioStressPanel";

const DISCLAIMER = "An estimate from measured betas, not a forecast.";

function okStress(): PortfolioStress {
  return {
    status: "ok",
    mode: "PAPER",
    as_of: "2026-09-14T13:00:00+00:00",
    shock: -0.2,
    disclaimer: DISCLAIMER,
    equity: 100000,
    positions: [
      {
        symbol: "AAPL",
        side: "long",
        own_qty: 50,
        price: 210,
        market_value: 10500,
        unrealized_pl: 120,
        strategies: ["MOMENTUM"],
        beta: 1.2,
        beta_ci: [1.05, 1.35],
        beta_n: 240,
        beta_reason: null,
        shock_loss: -2520,
        shock_loss_range: [-2835, -2205],
        weight_pct: 10.5,
        sector: { label: "XLK", rho: 0.82, n: 240, method: "nearest_sector_etf" },
      },
      {
        symbol: "NEWCO",
        side: "long",
        own_qty: 10,
        price: 30,
        market_value: 300,
        unrealized_pl: null,
        strategies: [],
        beta: null,
        beta_ci: null,
        beta_n: 12,
        beta_reason: "only 12 days of returns (needs 60)",
        shock_loss: null,
        shock_loss_range: null,
        weight_pct: 0.3,
        sector: { label: "unclassified", rho: null, n: 0, method: null },
      },
    ],
    broker_read_ok: true,
    broker_error: null,
    stress: {
      estimate: -2520,
      range: [-2835, -2205],
      covered_exposure: 10500,
      uncovered: [
        { symbol: "NEWCO", market_value: 300, reason: "only 12 days of returns (needs 60)" },
      ],
      equity: 100000,
      pct_of_equity: -2.52,
      breaker_tier: "WARN",
      breaker_tier_note:
        "Informational — the breaker measures the real trading day, not this estimate.",
    },
    historical_replay: {
      status: "not_in_history",
      n_sessions: 400,
      worst_spy_decline_pct: 8.1,
      window: ["2026-03-02", "2026-03-20"],
      note: "No SPY decline of 15% or more in the 400 cached sessions.",
    },
    correlation: [
      { a: "AAPL", b: "NEWCO", rho: null, n: 12, reason: "only 12 shared days (needs 60)" },
    ],
    concentration: {
      max_position_pct: 0.1,
      max_exposure_ratio: 1.5,
      source: "PAPER defaults",
      gross_exposure: 10800,
      exposure_ratio: 0.108,
      over_position_cap: ["AAPL"],
    },
    actions: [
      {
        text: "AAPL is 10.5% of equity, above the 10% per-position cap (PAPER defaults). Reducing it would bring the book back inside the cap.",
        label: "not an order",
      },
      {
        text: "1 position(s) have no usable beta and are not in the estimate.",
        label: "not an order",
      },
    ],
    benchmark: { symbol: "SPY", n_sessions: 400, source: "cache" },
  };
}

describe("PortfolioStressPanel", () => {
  it("renders the estimate and its share of equity", () => {
    stress = okStress();
    render(<PortfolioStressPanel />);
    const headline = screen.getByTestId("stress-headline");
    expect(headline.textContent).toContain("A -20% market move");
    expect(headline.textContent).toContain("-$2,520.00");
    expect(headline.textContent).toContain("-2.52% of equity");
    expect(screen.getByText("WARN")).toBeTruthy();
    expect(screen.getByText(DISCLAIMER)).toBeTruthy();
  });

  it("lists uncovered positions with their reason", () => {
    stress = okStress();
    render(<PortfolioStressPanel />);
    expect(
      screen.getByText(
        "not in the estimate: NEWCO — only 12 days of returns (needs 60)",
      ),
    ).toBeTruthy();
  });

  it("labels every observation as not an order", () => {
    stress = okStress();
    render(<PortfolioStressPanel />);
    expect(screen.getAllByText("not an order")).toHaveLength(2);
  });

  it("shows the not_in_history note", () => {
    stress = okStress();
    render(<PortfolioStressPanel />);
    expect(
      screen.getByText(/No SPY decline of 15% or more in the 400 cached sessions\./),
    ).toBeTruthy();
  });

  it("says not measured instead of $0 when no position has a beta (P.101 review S5)", () => {
    const s = okStress();
    stress = {
      ...s,
      stress: { ...s.stress!, estimate: null, range: null, pct_of_equity: null, breaker_tier: null,
                n_covered: 0, n_positions: 2 },
    };
    render(<PortfolioStressPanel />);
    const headline = screen.getByTestId("stress-headline");
    expect(headline.textContent).toContain("not measured");
    expect(headline.textContent).not.toContain("$0.00");
  });

  it("colours the KILL tiers as severe (P.101 review S6)", () => {
    expect(tierVariant("KILL_24H")).toBe("err");
    expect(tierVariant("KILL_7D")).toBe("err");
    expect(tierVariant("FLATTEN")).toBe("err");
    expect(tierVariant("PAUSE")).toBe("warn");
    expect(tierVariant("OK")).toBe("ok");
  });

  it("shows the reason when flat", () => {
    stress = {
      status: "flat",
      mode: "PAPER",
      as_of: "2026-09-14T13:00:00+00:00",
      shock: -0.2,
      disclaimer: DISCLAIMER,
      reason: "This system holds no open positions.",
      equity: 100000,
      positions: [],
    };
    render(<PortfolioStressPanel />);
    expect(screen.getByText("This system holds no open positions.")).toBeTruthy();
  });
});
