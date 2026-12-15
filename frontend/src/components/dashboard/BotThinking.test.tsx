/**
 * P.51 — BotThinking strip tests.
 *
 * Covers: per-strategy current-thought lines (incl. null-thought +
 * disabled states), the full-detail stream, per-strategy filter chips,
 * the baseline engine toggle/badge, and the empty state.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { ThoughtsResponse } from "../../types/thoughts";

let thoughtsData: ThoughtsResponse | undefined;

vi.mock("../../lib/hooks/useThoughts", () => ({
  useThoughts: () => ({ data: thoughtsData }),
}));

import { BotThinking } from "./BotThinking";

function mkResponse(): ThoughtsResponse {
  return {
    status: "ok",
    now: new Date().toISOString(),
    max_seq: 4,
    strategies: [
      {
        strategy_id: "MOMENTUM_V2",
        enabled: true,
        thought: {
          ts: new Date().toISOString(),
          text: "scanned 18 · spread ×3 · best score 3.1 < 4.5 · no entry",
          kind: "summary",
          engine: "primary",
          seq: 3,
        },
        stale_s: 4.2,
      },
      {
        strategy_id: "ORB_BREAKOUT",
        enabled: true,
        thought: null,
        stale_s: null,
      },
      {
        strategy_id: "HELLO_WORLD",
        enabled: false,
        thought: null,
        stale_s: null,
      },
    ],
    stream: [
      {
        seq: 4,
        ts: new Date().toISOString(),
        strategy_id: "MOMENTUM_V2",
        kind: "skip",
        symbol: "AAPL",
        text: "AAPL spread 12.3bps > 10.0 cap",
        engine: "primary",
      },
      {
        seq: 2,
        ts: new Date().toISOString(),
        strategy_id: "ORB_BREAKOUT",
        kind: "gate",
        symbol: null,
        text: "building opening range (9:30–10:00 ET)",
        engine: "primary",
      },
      {
        seq: 1,
        ts: new Date().toISOString(),
        strategy_id: "MOMENTUM_V2",
        kind: "skip",
        symbol: "MSFT",
        text: "MSFT score 2.1 < 4.5 min",
        engine: "baseline",
      },
    ],
  };
}

beforeEach(() => {
  localStorage.clear();
  thoughtsData = mkResponse();
});

describe("BotThinking", () => {
  it("renders per-strategy current-thought lines", () => {
    render(<BotThinking />);
    expect(screen.getByTestId("bot-thinking")).toBeInTheDocument();
    expect(
      screen.getByText(/scanned 18 · spread ×3 · best score 3.1 < 4.5/),
    ).toBeInTheDocument();
    // Never-thought strategy shows the waiting line.
    expect(
      screen.getByText(/no thoughts yet — waiting for first evaluation/),
    ).toBeInTheDocument();
    // Disabled strategy says so.
    expect(screen.getByText("disabled")).toBeInTheDocument();
  });

  it("streams full per-symbol gate detail (primary only by default)", () => {
    render(<BotThinking />);
    const stream = screen.getByTestId("bot-thinking-stream");
    expect(
      within(stream).getByText(/AAPL spread 12.3bps > 10.0 cap/),
    ).toBeInTheDocument();
    expect(
      within(stream).getByText(/building opening range/),
    ).toBeInTheDocument();
    // The baseline-engine entry is hidden until toggled.
    expect(
      within(stream).queryByText(/MSFT score 2.1 < 4.5 min/),
    ).not.toBeInTheDocument();
  });

  it("baseline toggle reveals baseline-tagged thoughts (before/after)", () => {
    render(<BotThinking />);
    const stream = screen.getByTestId("bot-thinking-stream");
    // BEFORE: baseline-engine entry hidden under the default filter.
    expect(
      within(stream).queryByText(/MSFT score 2.1 < 4.5 min/),
    ).not.toBeInTheDocument();
    const toggle = screen.getByRole("button", {
      name: /primary engine thoughts only/i,
    });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(toggle);
    // AFTER: baseline entry visible + pressed state flipped.
    expect(
      within(stream).getByText(/MSFT score 2.1 < 4.5 min/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /primary and baseline/i }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("pause-on-hover freezes the stream until mouse leaves", () => {
    const { rerender } = render(<BotThinking />);
    const stream = screen.getByTestId("bot-thinking-stream");
    fireEvent.mouseEnter(stream);

    // New data arrives while hovering — the frozen snapshot stays.
    thoughtsData = {
      ...mkResponse(),
      stream: [
        {
          seq: 99,
          ts: new Date().toISOString(),
          strategy_id: "MOMENTUM_V2",
          kind: "emit",
          symbol: "NVDA",
          text: "NVDA BUY — fresh row while paused",
          engine: "primary",
        },
      ],
      max_seq: 99,
    };
    rerender(<BotThinking />);
    expect(
      within(stream).queryByText(/fresh row while paused/),
    ).not.toBeInTheDocument();
    expect(
      within(stream).getByText(/AAPL spread 12.3bps > 10.0 cap/),
    ).toBeInTheDocument();

    // Mouse leaves — the live stream resumes.
    fireEvent.mouseLeave(stream);
    expect(
      within(stream).getByText(/fresh row while paused/),
    ).toBeInTheDocument();
  });

  it("filter chip narrows the stream to one strategy", () => {
    render(<BotThinking />);
    fireEvent.click(screen.getByRole("button", { name: "ORB_BREAKOUT" }));
    const stream = screen.getByTestId("bot-thinking-stream");
    expect(
      within(stream).getByText(/building opening range/),
    ).toBeInTheDocument();
    expect(
      within(stream).queryByText(/AAPL spread 12.3bps/),
    ).not.toBeInTheDocument();
  });

  it("renders a blocked-reason line for capability-blocked strategies", () => {
    // P.55 — e.g. LLM_EVENT without an Anthropic key: the strategy
    // never registers, but the operator must SEE why.
    thoughtsData = {
      ...mkResponse(),
      strategies: [
        ...mkResponse().strategies,
        {
          strategy_id: "LLM_EVENT",
          enabled: false,
          thought: null,
          stale_s: null,
          blocked_reason: "needs Anthropic key — add in Settings",
        },
      ],
    };
    render(<BotThinking />);
    expect(
      screen.getByText(/blocked — needs Anthropic key — add in Settings/),
    ).toBeInTheDocument();
  });

  it("shows the waiting empty state before any thoughts exist", () => {
    thoughtsData = {
      status: "ok",
      now: new Date().toISOString(),
      max_seq: 0,
      strategies: [],
      stream: [],
    };
    render(<BotThinking />);
    expect(
      screen.getByText(/waiting for the engine's first evaluation cycle/),
    ).toBeInTheDocument();
  });
});
