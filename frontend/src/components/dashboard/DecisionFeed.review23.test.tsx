/**
 * P.103 round 23 — two LIVE DECISIONS rows after review round 2.
 *
 * - DATA_FEED_RECOVERED with the stream not judged read "not judged —
 *   outside market hours" even when written in the open's first 10 minutes,
 *   IN market hours, for a real recovery. The payload now says why
 *   (`stream_not_judged`); an older row without it is read by its time.
 * - MODE_SWITCH_REVERT_FAILED said open positions keep their stop and target
 *   orders at the broker; an intraday position's expire at the close and a
 *   resting entry order can fill. DEMO's positions are virtual.
 *
 * Tests named "control" pass on the round-22 DecisionFeed.tsx too; every
 * other test fails there and passes now.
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

// Tue Sep 22 2026: 13:35Z is 09:35 ET (in the open's first 10 minutes);
// 21:00Z is 17:00 ET (after the close).
function row(action: string, payload: Record<string, unknown>, ts = "2026-09-22T13:35:00"): AuditItem {
  return { id: 1, ts, action, user: "system", payload };
}

function onlyRow(): { headline: string; detail: string | null } {
  const items = screen.getAllByRole("listitem");
  expect(items).toHaveLength(1);
  const text = items[0]!.children[2];
  return {
    headline: text?.children[0]?.textContent ?? "",
    detail: text?.children[1]?.textContent ?? null,
  };
}

const NOTE =
  "The websocket stream is only judged in market hours (from 10 minutes " +
  "after the open), so this row does not say whether it is delivering. " +
  "The newest core bar from the stream ended 40 s ago.";

beforeEach(() => setItems([]));

describe("DecisionFeed — a recovery in the open's first 10 minutes", () => {
  it("reads as a recovery when the payload says the open's first minutes", () => {
    setItems([row("DATA_FEED_RECOVERED", {
      core_stream_stopped: null, note: NOTE, stream_not_judged: "opening_minutes",
    })]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toMatch(/^Market-data feed recovered/);
    expect(r.headline).not.toMatch(/outside market hours/);
    expect(r.detail).toBe(NOTE);
  });

  // P.103 round 25 — deliberately updated. Round 23 guessed the reason from
  // an older row's timestamp; the round-3 review showed the guess reads the
  // 16:00 ET row the close's own clock flip writes as the open's first
  // minutes (its boundary counts 16:00 as in hours) and headlines it green.
  // A row that does not say why is no longer read as a recovery.
  it("an older row (no reason field) is not read as a recovery", () => {
    setItems([row("DATA_FEED_RECOVERED", { core_stream_stopped: null, note: NOTE })]);
    render(<DecisionFeed />);
    expect(onlyRow().headline).toBe(
      "Market-data feed not judged — outside market hours",
    );
  });

  it("control: a row written after the close still reads as not judged", () => {
    setItems([row("DATA_FEED_RECOVERED", {
      core_stream_stopped: null, note: NOTE, stream_not_judged: "market_closed",
    }, "2026-09-22T21:00:00")]);
    render(<DecisionFeed />);
    expect(onlyRow().headline).toBe("Market-data feed not judged — outside market hours");
  });
});

describe("DecisionFeed — what a failed switch back leaves", () => {
  it("says intraday stops expire at the close and a resting entry can fill", () => {
    setItems([row("MODE_SWITCH_REVERT_FAILED", {
      old_mode: "LIVE", attempted_mode: "PAPER", reason: "rebuild_failed", mode: "LIVE",
    })]);
    render(<DecisionFeed />);
    const d = onlyRow().detail ?? "";
    expect(d).toMatch(/^rebuild_failed · relaunch the app now: KILL and the daily-loss breaker are down/);
    expect(d).toMatch(/expire at the close/);
    expect(d).toMatch(/resting entry order can fill/);
  });

  it("from DEMO, says the positions are virtual", () => {
    setItems([row("MODE_SWITCH_REVERT_FAILED", {
      old_mode: "DEMO", attempted_mode: "PAPER", reason: "rebuild_failed", mode: "DEMO",
    })]);
    render(<DecisionFeed />);
    const d = onlyRow().detail ?? "";
    expect(d).toMatch(/virtual/);
    expect(d).not.toMatch(/at the broker/);
  });
});
