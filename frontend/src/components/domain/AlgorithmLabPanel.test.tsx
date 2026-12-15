/**
 * P.101 C1 — the Algorithm Lab shows only real stored backtests: no invented
 * "recent runs", no inputs nothing reads, no SAVE with no handler, and an
 * honest note where the build can't run the backtest tool.
 */
import { render, screen, fireEvent } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const caps = { data: { status: "ok", run_available: true, reason: null as string | null } };
const NO_RESULTS = { data: { status: "no_results", result: null as unknown, hint: "Run the CLI." } };
const results = { current: NO_RESULTS };

vi.mock("../../lib/hooks/useStrategies", () => ({
  useStrategies: () => ({ data: { strategies: [{ id: "RSI2_REVERSION" }] } }),
}));
vi.mock("../../lib/hooks/useBacktest", () => ({
  useBacktestCapabilities: () => caps,
  useBacktestResults: () => results.current,
  useBacktestRunStatus: () => ({ data: undefined }),
  startBacktestRun: vi.fn(),
}));
vi.mock("./EventInsight", () => ({ EventInsight: () => null }));
vi.mock("../charts/EquityCurveLightweight", () => ({ EquityCurveLightweight: () => null }));
vi.mock("@tanstack/react-query", () => ({ useQueryClient: () => ({ invalidateQueries: vi.fn() }) }));

import { AlgorithmLabPanel } from "./AlgorithmLabPanel";

describe("AlgorithmLabPanel", () => {
  beforeEach(() => {
    caps.data = { status: "ok", run_available: true, reason: null };
    results.current = NO_RESULTS;
  });

  it("shows a stored fixture result re-graded, with the reason", () => {
    results.current = {
      data: {
        status: "ok",
        hint: "",
        result: {
          strategy: "PairsStatArbStrategy", from_date: "2021-01-01", to_date: "2026-06-01",
          capital: 100000, n_trades: 16, win_rate: 1, gross_pnl: 10, total_costs: 1, net_pnl: 9,
          avg_win: 1, avg_loss: 0, profit_factor: 9, max_drawdown_pct: 0,
          sharpe_gross_annualized: 35, sharpe_net_annualized: 34.86, sortino_net_annualized: 40,
          calmar_net: 1, dsr: 0.99, cost_drag_pct: 1, cost_breakdown: {},
          bar_source: "pairs_replay", realized_vol_observed: null,
          verdict: "NO_EDGE", stored_verdict: "EDGE_DETECTED",
          verdict_note: "Run on fixture data (pairs_replay), which proves the pipeline, not a market edge.",
          started_at: "", finished_at: "", equity_curve: null, equity_curve_dates: null,
        },
      },
    };
    render(<AlgorithmLabPanel chromeless />);
    fireEvent.change(screen.getByLabelText("STRATEGY"), { target: { value: "RSI2_REVERSION" } });
    expect(screen.getByText("NO_EDGE")).toBeTruthy();
    expect(screen.queryByText("EDGE_DETECTED")).toBeNull();
    expect(screen.getByText(/proves the pipeline, not a market edge/)).toBeTruthy();
  });

  it("carries no invented run history, dead inputs or dead buttons", () => {
    render(<AlgorithmLabPanel chromeless />);
    expect(screen.queryByText("RECENT RUNS")).toBeNull();
    expect(screen.queryByText("FIXTURE")).toBeNull();
    expect(screen.queryByText("SAVE")).toBeNull();
    expect(screen.queryByText(/MIN SCORE/i)).toBeNull();
    expect(screen.queryByText("+ NEW")).toBeNull();
  });

  it("offers a run where the build can start one", () => {
    render(<AlgorithmLabPanel chromeless />);
    fireEvent.change(screen.getByLabelText("STRATEGY"), { target: { value: "RSI2_REVERSION" } });
    expect(screen.getByText("RUN BACKTEST")).toBeTruthy();
    expect(screen.getByText("Run the CLI.")).toBeTruthy();
  });

  it("says why when the installed app can't run the backtest tool", () => {
    caps.data = { status: "ok", run_available: false, reason: "Backtests can't be started from the installed app." };
    render(<AlgorithmLabPanel chromeless />);
    fireEvent.change(screen.getByLabelText("STRATEGY"), { target: { value: "RSI2_REVERSION" } });
    expect(screen.queryByText("RUN BACKTEST")).toBeNull();
    expect(screen.getByText("Backtests can't be started from the installed app.")).toBeTruthy();
  });
});
