/**
 * P.103 round 22 — two LIVE DECISIONS rows that said more than they knew.
 *
 * - MODE_SWITCH_FAILED said "back on <old mode>" even when the switch back
 *   failed too (its red MODE_SWITCH_REVERT_FAILED row sat next to it). The
 *   row now carries `revert_ok`, and says "back on" only when it is true.
 * - DATA_FEED_RECOVERED written because the check stopped judging at the
 *   close (core_stream_stopped null, with a "not judged" note) headlined a
 *   green "recovered". It now reads as a neutral "not judged" row.
 *
 * Tests named "control" pass on the round-21 DecisionFeed.tsx too; every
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

function row(action: string, payload: Record<string, unknown>): AuditItem {
  return { id: 1, ts: "2026-09-22T14:00:00", action, user: "system", payload };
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

beforeEach(() => setItems([]));

describe("DecisionFeed — a failed mode switch says 'back on' only when it was", () => {
  it("the switch back failed too: no 'back on'", () => {
    setItems([row("MODE_SWITCH_FAILED", {
      old_mode: "PAPER", attempted_mode: "LIVE", reason: "rebuild_failed", revert_ok: false,
    })]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe("Mode switch to LIVE failed");
    expect(r.headline).not.toMatch(/back on/);
  });

  it("an older row with no revert_ok makes no claim either", () => {
    setItems([row("MODE_SWITCH_FAILED", {
      old_mode: "PAPER", attempted_mode: "LIVE", reason: "rebuild_failed",
    })]);
    render(<DecisionFeed />);
    expect(onlyRow().headline).toBe("Mode switch to LIVE failed");
  });

  it("control: a switch back that worked says so", () => {
    setItems([row("MODE_SWITCH_FAILED", {
      old_mode: "PAPER", attempted_mode: "LIVE", reason: "rebuild_failed", revert_ok: true,
    })]);
    render(<DecisionFeed />);
    expect(onlyRow().headline).toBe("Mode switch to LIVE failed — back on PAPER");
  });
});

describe("DecisionFeed — a feed row written because the check stopped judging", () => {
  const NOTE =
    "The websocket stream is only judged in market hours (from 10 minutes " +
    "after the open), so this row does not say whether it is delivering. " +
    "The newest core bar from the stream ended 18650 s ago.";

  it("reads as not judged, not as recovered", () => {
    // P.103 round 23 — updated: the backend now stamps why the stream was
    // not judged; this row (written at the close) says market_closed. A row
    // without the stamp is read by its time (see review23).
    setItems([row("DATA_FEED_RECOVERED", {
      core_stream_stopped: null, note: NOTE, stream_not_judged: "market_closed",
    })]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe("Market-data feed not judged — outside market hours");
    expect(r.headline).not.toMatch(/recovered/);
    expect(r.detail).toBe(NOTE);
  });

  it("control: a recovery judged in market hours still says recovered", () => {
    setItems([row("DATA_FEED_RECOVERED", { core_stream_stopped: false })]);
    render(<DecisionFeed />);
    expect(onlyRow().headline).toBe("Market-data feed recovered");
  });
});

describe("DecisionFeed — a failed switch back reads as an emergency", () => {
  it("says KILL and the loss breaker are down and to relaunch now", () => {
    setItems([row("MODE_SWITCH_REVERT_FAILED", {
      old_mode: "PAPER", attempted_mode: "LIVE", reason: "rebuild_failed", mode: "PAPER",
    })]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe(
      "Mode switch to LIVE failed and PAPER could not be rebuilt — nothing is trading",
    );
    // P.103 round 23 — updated: an intraday position's stop and target
    // expire at the close, and a resting entry order can fill (review23).
    expect(r.detail).toBe(
      "rebuild_failed · relaunch the app now: KILL and the daily-loss breaker are down; " +
        "open positions keep only the stop and target orders already at the broker " +
        "(an intraday position's expire at the close), and a resting entry order can fill",
    );
  });
});
