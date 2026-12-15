/** P.58.D — TradeOutcomeExplainer renders the narrative + AI + chips. */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import type { WhyPnlResponse } from "../../types/api";

let resp: WhyPnlResponse | undefined;
let loading = false;

vi.mock("../../lib/hooks/useAttribution", () => ({
  useWhyPnl: () => ({ data: resp, isLoading: loading, error: null }),
}));

import { TradeOutcomeExplainer } from "./TradeOutcomeExplainer";

const trade = { id: 7, symbol: "META", side: "BUY" } as never;

beforeEach(() => {
  loading = false;
  resp = undefined;
});

describe("TradeOutcomeExplainer", () => {
  it("renders the deterministic narrative + driver chips", () => {
    resp = {
      status: "ok",
      trade_id: 7,
      narrative: "BUY META at $600.00 hit its take-profit target at $624.00.",
      drivers: { price_move_pct: 0.04, hold_seconds: 1380, spy_move_pct: -0.004 },
      llm_narrative: null,
    };
    render(<TradeOutcomeExplainer trade={trade} />);
    expect(screen.getByText(/hit its take-profit target/)).toBeInTheDocument();
    expect(screen.getByText(/Why this trade made/i)).toBeInTheDocument();
    expect(screen.getByText("+4.00%")).toBeInTheDocument(); // price move chip
    expect(screen.getByText("23m")).toBeInTheDocument(); // hold chip
  });

  it("renders the AI paragraph when present", () => {
    resp = {
      status: "ok",
      trade_id: 7,
      narrative: "Deterministic.",
      drivers: {},
      llm_narrative: "The momentum held and SPY didn't fight it.",
    };
    render(<TradeOutcomeExplainer trade={trade} />);
    expect(
      screen.getByText(/The momentum held and SPY didn't fight it/),
    ).toBeInTheDocument();
  });

  it("shows a graceful empty state on not_found", () => {
    resp = { status: "not_found", trade_id: 7 };
    render(<TradeOutcomeExplainer trade={trade} />);
    expect(screen.getByText(/No explanation available/i)).toBeInTheDocument();
  });
});
