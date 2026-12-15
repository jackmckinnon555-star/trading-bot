/**
 * P.101 H — SessionChecklistCard tests.
 *
 * Attention items render first, a block that couldn't be read says so in its
 * own section, a wall-clock market clock shows its caveat, and an
 * acknowledged brief shows "Reviewed at" instead of the button.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { SessionBrief } from "../../types/p101";

let brief: SessionBrief | undefined;

const idleMutation = () => ({
  mutate: vi.fn(),
  isPending: false,
  data: undefined,
  error: null,
});

vi.mock("../../lib/hooks/useP101", () => ({
  useSessionBrief: () => ({ data: brief, error: null, isLoading: false }),
  useRefreshSessionBrief: () => idleMutation(),
  useAcknowledgeSessionBrief: () => idleMutation(),
}));

import { SessionChecklistCard } from "./SessionChecklistCard";

const CAVEAT =
  "Market clock is the wall clock — holidays and early closes aren't known.";

function makeBrief(): SessionBrief {
  return {
    status: "ok",
    session_date: "2026-09-14",
    generated_at: "2026-09-14T12:30:00+00:00",
    mode: "PAPER",
    blocks: {
      health: {
        ok: true,
        data: {
          overall: "green",
          reasons: [],
          engine_running: true,
          paused: false,
          kill_switch_engaged: false,
          kill_reason_decoded: null,
          breaker_tier: "OK",
          strategies_armed: 4,
          data_source: "alpaca",
          feed_degraded: false,
          open_incidents: 0,
          idle_reason: null,
          idle_detail: null,
        },
        error: null,
      },
      readiness: {
        ok: true,
        data: { applies: false, note: "LIVE readiness applies only in LIVE (running PAPER)." },
        error: null,
      },
      pdt: {
        ok: true,
        data: { applies: false, note: "The day-trade rule is enforced only on the LIVE account." },
        error: null,
      },
      expiring: { ok: true, data: { items: [] }, error: null },
      positions: {
        ok: true,
        data: {
          positions: [],
          gross_exposure: 0,
          n_priced: 0,
          n_unpriced: 0,
          broker_read_ok: true,
          error: null,
        },
        error: null,
      },
      earnings: {
        ok: false,
        data: null,
        error: "earnings_calendar_unavailable",
      },
      market: { ok: true, data: { regime: null, vix: { value: 17.25, age_s: 120 } }, error: null },
      schedule: {
        ok: true,
        data: {
          clock: {
            is_open: false,
            next_open: null,
            next_close: null,
            source: "wall_clock",
            caveat: CAVEAT,
          },
          strategies: [
            {
              strategy_id: "ORB",
              start_et: "09:45",
              end_et: "15:30",
              kind: "declared",
              note: null,
              enabled: true,
            },
            {
              strategy_id: "EARNINGS_DRIFT",
              start_et: null,
              end_et: null,
              kind: "event_driven",
              note: "Enters only around scheduled calendar events.",
              enabled: false,
            },
          ],
          events: [
            { at: "2026-09-14T20:00:00+00:00", event: "market_close", label: "Market close" },
          ],
        },
        error: null,
      },
    },
    attention: [
      "Couldn't read earnings: earnings_calendar_unavailable",
      "2 open incident(s).",
    ],
    acknowledged: null,
    push: { enabled: true, at_et: "08:30", last: null },
  };
}

describe("SessionChecklistCard", () => {
  it("renders attention items", () => {
    brief = makeBrief();
    render(<SessionChecklistCard />);
    expect(screen.getByText("BEFORE THE OPEN · 2026-09-14")).toBeTruthy();
    expect(
      screen.getByText("Couldn't read earnings: earnings_calendar_unavailable"),
    ).toBeTruthy();
    expect(screen.getByText("2 open incident(s).")).toBeTruthy();
  });

  it("shows a calm line when nothing needs attention", () => {
    brief = { ...makeBrief(), attention: [] };
    render(<SessionChecklistCard />);
    expect(screen.getByText("Nothing needs attention.")).toBeTruthy();
  });

  it("renders a block error in its section", () => {
    brief = makeBrief();
    render(<SessionChecklistCard />);
    expect(
      screen.getByText("Couldn't read: earnings_calendar_unavailable"),
    ).toBeTruthy();
  });

  it("shows the wall-clock caveat and strategy windows", () => {
    brief = makeBrief();
    render(<SessionChecklistCard />);
    expect(screen.getByText(CAVEAT)).toBeTruthy();
    expect(screen.getByText(/ORB 09:45–15:30 ET/)).toBeTruthy();
    expect(screen.getByText(/EARNINGS_DRIFT event-driven \(disabled\)/)).toBeTruthy();
    expect(screen.getByText("Push: daily at 08:30 ET · none sent yet")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Mark reviewed" })).toBeTruthy();
  });

  it("shows Reviewed at once acknowledged", () => {
    brief = {
      ...makeBrief(),
      acknowledged: { session_date: "2026-09-14", at: "2026-09-14T12:45:00+00:00", by: "operator" },
    };
    render(<SessionChecklistCard />);
    expect(screen.getByText(/Reviewed at/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Mark reviewed" })).toBeNull();
  });
});
