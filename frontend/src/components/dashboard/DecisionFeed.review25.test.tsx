/**
 * P.103 round 25 — two LIVE DECISIONS rows after reviewing rounds 23/24.
 *
 * - KILL_SWITCH_ENGAGED_API is written before the endpoint decides whether
 *   the flatten is complete, so "flat-all complete" was a claim nothing
 *   backed: a re-press that landed while the first flatten was still running
 *   carries zeros (and its KILL_SWITCH_INCOMPLETE row is suppressed), and a
 *   press that finished with positions it could not confirm closed read the
 *   same. The headline follows the payload now.
 * - A DATA_FEED_RECOVERED row written before the payload carried
 *   `stream_not_judged` does not say why the stream was not judged, so it is
 *   no longer guessed from the row's time (that guess read the 16:00 ET row
 *   the close's own clock flip writes as the open's first minutes).
 *
 * Tests named "control" pass on the round-24 DecisionFeed.tsx too.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

interface AuditItem {
  id: number;
  ts: string;
  action: string;
  user: string;
  payload: Record<string, unknown>;
}

let mockReturn: { data: { items: AuditItem[] }; error: null; isLoading: boolean };

vi.mock("../../lib/hooks/useAudit", () => ({
  useAuditRecent: () => mockReturn,
}));

import { DecisionFeed } from "./DecisionFeed";

function setItems(items: AuditItem[]) {
  mockReturn = { data: { items }, error: null, isLoading: false };
}

function row(action: string, payload: Record<string, unknown>, ts = "2026-09-22T13:35:00"): AuditItem {
  return { id: 1, ts, action, user: "operator", payload };
}

function headline(): string {
  const items = screen.getAllByRole("listitem");
  expect(items).toHaveLength(1);
  return items[0]!.children[2]?.children[0]?.textContent ?? "";
}

beforeEach(() => setItems([]));

describe("DecisionFeed — what a KILL row may claim", () => {
  it("a re-press that landed mid-flatten does not read as flat", () => {
    setItems([row("KILL_SWITCH_ENGAGED_API", {
      reason: "operator_kill_via_ui", already_engaged: true, in_progress: true,
      orders_canceled: 0, positions_closed: 0, own_rows: 0,
    })]);
    render(<DecisionFeed />);
    expect(headline()).toBe("Kill switch engaged — flatten NOT confirmed");
  });

  it("a press that could not confirm every close does not read as flat", () => {
    setItems([row("KILL_SWITCH_ENGAGED_API", {
      reason: "operator_kill_via_ui", unverified: 2, own_rows: 3,
      orders_canceled: 4, positions_closed: 1,
    })]);
    render(<DecisionFeed />);
    expect(headline()).toBe("Kill switch engaged — flatten NOT confirmed");
  });

  it("a kill that confirmed every close still reads as flat", () => {
    setItems([row("KILL_SWITCH_ENGAGED_API", {
      reason: "operator_kill_via_ui", unverified: 0, own_rows: 2,
      orders_canceled: 3, positions_closed: 2,
    })]);
    render(<DecisionFeed />);
    expect(headline()).toBe("Kill switch engaged — flat-all complete");
  });
});

const NOTE =
  "The websocket stream is only judged in market hours (from 10 minutes " +
  "after the open), so this row does not say whether it is delivering.";

describe("DecisionFeed — a not-judged feed row that does not say why", () => {
  it("an older row is not read as a recovery from its timestamp", () => {
    // 20:00Z is 16:00 ET — the close's own clock flip writes this row.
    setItems([row("DATA_FEED_RECOVERED", {
      core_stream_stopped: null, note: NOTE,
    }, "2026-09-22T20:00:00")]);
    render(<DecisionFeed />);
    expect(headline()).toBe("Market-data feed not judged — outside market hours");
  });

  it("control: a row that says the open's first minutes still reads as a recovery", () => {
    setItems([row("DATA_FEED_RECOVERED", {
      core_stream_stopped: null, note: NOTE, stream_not_judged: "opening_minutes",
    })]);
    render(<DecisionFeed />);
    expect(headline()).toMatch(/^Market-data feed recovered/);
  });
});
