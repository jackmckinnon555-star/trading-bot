/**
 * P.101 G — JournalReviewPanel tests.
 *
 * The "hypotheses, not rules" header is shown, a suppressed row renders an
 * em dash with the sample threshold, missed opportunities state that what
 * they would have made is unknown, and anchor_missing shows the reason.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { JournalReview } from "../../types/p101";

let review: JournalReview | undefined;

vi.mock("../../lib/hooks/useP101", () => ({
  useJournalReview: () => ({ data: review, error: null, isLoading: false }),
  useJournalNarrative: () => ({
    mutate: vi.fn(),
    isPending: false,
    data: undefined,
    error: null,
    variables: undefined,
  }),
}));

import { JournalReviewPanel } from "./JournalReviewPanel";

const HEADER = "Hypotheses to pre-register in docs/RESEARCH_LOG.md — not rules.";

function okReview(): JournalReview {
  return {
    status: "ok",
    header: HEADER,
    mode: "PAPER",
    n_trades: 12,
    requested_n: 20,
    anchor: { at: null, label: "all_time" },
    excluded: { estimated_mark: 2 },
    min_n: 5,
    summary: { n: 12, suppressed: false, win_rate: 0.583, avg_pnl: 4.1, total_pnl: 49.2 },
    findings: [
      {
        key: "exit_mix",
        title: "How trades exit",
        rows: [
          { label: "stop", n: 8, suppressed: false, win_rate: 0.25, avg_pnl: -6.5, total_pnl: -52 },
          { label: "target", n: 4, suppressed: true, win_rate: null, avg_pnl: null, total_pnl: null },
        ],
      },
      {
        key: "streaks",
        title: "Streaks",
        n: 12,
        longest_winning: 3,
        longest_losing: 4,
        current: { length: 2, kind: "winning" },
      },
      {
        key: "slippage",
        title: "Execution slippage (adverse = positive bps)",
        entry: { n: 12, median_bps: 3.4, suppressed: false },
        exit: { n: 3, median_bps: null, suppressed: true },
        round_trip: { n: 3, median_bps: null, suppressed: true },
      },
    ],
    notes: [
      { trade_id: 7, symbol: "AAPL", exit_date: "2026-09-10", pnl: -12.5, note: "Chased the open." },
    ],
    worst_trades: [
      { trade_id: 7, symbol: "AAPL", pnl: -12.5, narrative: "Stopped out as SPY fell 1.1%.", drivers: {} },
    ],
    missed_opportunities: {
      n: 3,
      by_reason: [{ reason: "risk_cap", n: 3 }],
      other_mode_rows: 0,
      counterfactual: null,
      note: "Counted once per strategy, symbol, side and day. What they would have made is unknown.",
    },
  };
}

describe("JournalReviewPanel", () => {
  it("shows the header", () => {
    review = okReview();
    render(<JournalReviewPanel />);
    expect(screen.getByTestId("journal-review-header").textContent).toBe(HEADER);
  });

  it("renders a suppressed row as a dash with the threshold", () => {
    review = okReview();
    render(<JournalReviewPanel />);
    expect(screen.getByText("— (n < 5)")).toBeTruthy();
    // the unsuppressed row keeps its numbers
    expect(screen.getByText("25.0%")).toBeTruthy();
    expect(screen.getByText("Chased the open.", { exact: false })).toBeTruthy();
  });

  it("says what missed opportunities would have made is unknown", () => {
    review = okReview();
    render(<JournalReviewPanel />);
    expect(screen.getByText("What they would have made: unknown")).toBeTruthy();
    expect(screen.getByText("risk_cap · n 3")).toBeTruthy();
  });

  it("says when the skip scan reached its cap, and only then", () => {
    review = okReview();
    const { unmount } = render(<JournalReviewPanel />);
    expect(screen.queryByText(/20,000-row cap/)).toBeNull();
    unmount();

    const capped = okReview();
    if (capped.status === "ok" && capped.missed_opportunities) {
      capped.missed_opportunities.truncated = true;
    }
    review = capped;
    render(<JournalReviewPanel />);
    expect(screen.getByText(/20,000-row cap/)).toBeTruthy();
  });

  it("shows the reason when the anchor is missing", () => {
    review = {
      status: "anchor_missing",
      header: HEADER,
      mode: "LIVE",
      reason:
        "No LIVE P/L starting point is recorded yet, so there is no own-book window to review.",
    };
    render(<JournalReviewPanel />);
    expect(
      screen.getByText(
        "No LIVE P/L starting point is recorded yet, so there is no own-book window to review.",
      ),
    ).toBeTruthy();
    expect(screen.getByTestId("journal-review-header")).toBeTruthy();
  });
});
