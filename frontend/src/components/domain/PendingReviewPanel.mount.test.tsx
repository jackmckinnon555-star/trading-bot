/**
 * P.101 B3 — the approvals panel on the dashboard: invisible when nothing is
 * waiting, and each row says which mode the proposal was made in.
 */
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

const listState: { data: { items: unknown[] } | undefined; isLoading: boolean; error: unknown } = {
  data: { items: [] },
  isLoading: false,
  error: null,
};

vi.mock("../../lib/hooks/usePendingReview", () => ({
  usePendingReview: () => listState,
  useDecideReview: () => ({ mutate: vi.fn(), isPending: false }),
}));

import { PendingReviewPanel } from "./PendingReviewPanel";

const row = (over: Record<string, unknown> = {}) => ({
  id: 7,
  tenant_id: "default",
  strategy_id: "LLM_EVENT",
  symbol: "AAPL",
  side: "BUY",
  proposed_at: "2030-07-03T15:45:00",
  decision_window_until: "2030-07-03T16:00:00",
  decision: "PENDING",
  decided_at: null,
  decided_by: null,
  decided_reason: null,
  rationale: "8-K beat",
  confidence: 0.6,
  extra: null,
  proposal_type: "TRADE",
  mode: "PAPER",
  ...over,
});

describe("PendingReviewPanel on the dashboard", () => {
  it("renders nothing when the queue is empty", () => {
    listState.data = { items: [] };
    const { container } = render(<PendingReviewPanel hideWhenEmpty />);
    expect(container.innerHTML).toBe("");
  });

  it("renders nothing while loading", () => {
    listState.data = undefined;
    listState.isLoading = true;
    const { container } = render(<PendingReviewPanel hideWhenEmpty />);
    expect(container.innerHTML).toBe("");
    listState.isLoading = false;
  });

  it("shows waiting rows with the mode they were proposed in", () => {
    listState.data = { items: [row()] };
    render(<PendingReviewPanel hideWhenEmpty />);
    expect(screen.getByText("AWAITING REVIEW · 1")).toBeTruthy();
    expect(screen.getByText("PAPER")).toBeTruthy();
    expect(screen.getByText("APPROVE")).toBeTruthy();
  });

  it("omits the mode tag on a pre-p50.1 row", () => {
    listState.data = { items: [row({ mode: null })] };
    render(<PendingReviewPanel hideWhenEmpty />);
    expect(screen.queryByText("PAPER")).toBeNull();
  });
});
