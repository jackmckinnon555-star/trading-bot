/**
 * P.103 (round 21) — LIVE DECISIONS rows.
 *
 * KR1: a Start that lifted the kill but could not read or update the saved
 * kill named "this mode" — the feed is not filtered by mode, so it read as
 * the mode on screen. The row now names the mode it was pressed in, and in
 * DEMO says what is true there (a relaunch clears DEMO's saved kill).
 *
 * CG1: DATA_FEED_DEGRADED showed "last real bar Ns old" from the broker
 * stamp, which the REST poll keeps fresh while the websocket stream is dead.
 * When the stream stopped, the row now says so and shows the row's own note;
 * a DATA_FEED_RECOVERED written off hours shows its "not judged" note.
 *
 * Mode switch: MODE_SWITCH_FAILED and MODE_SWITCH_REVERT_FAILED never
 * reached the feed.
 *
 * Tests named "control" pass on the pre-P.103 DecisionFeed.tsx too; every
 * other test fails there and passes now.
 *
 * NOTE: the mock returns a STABLE object reference (see DecisionFeed.test.tsx).
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";

interface AuditItem {
  id: number;
  ts: string;
  action: string;
  user: string;
  payload: Record<string, unknown>;
}

let mockReturn: {
  data: { items: AuditItem[] };
  error: null;
  isLoading: boolean;
};

vi.mock("../../lib/hooks/useAudit", () => ({
  useAuditRecent: () => mockReturn,
}));

import { DecisionFeed } from "./DecisionFeed";

function setItems(items: AuditItem[]) {
  mockReturn = { data: { items }, error: null, isLoading: false };
}

function row(action: string, payload: Record<string, unknown>): AuditItem {
  return { id: 1, ts: "2026-09-21T14:00:00", action, user: "system", payload };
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

beforeEach(() => {
  try {
    localStorage.clear();
  } catch {
    /* ignore */
  }
  setItems([]);
});

const LEFT = "The saved kill could not be read or updated and was left as it is: ";

describe("DecisionFeed — the stored kill row names its mode (KR1)", () => {
  it("LIVE: the kill that comes back is LIVE's", () => {
    setItems([row("KILL_SWITCH_CLEARED_API", {
      via: "control_start", stored_kill_row_unchanged: true, mode: "LIVE",
    })]);
    render(<DecisionFeed />);
    expect(onlyRow().detail).toBe(
      LEFT + "if a kill for LIVE is saved there, it comes back at the next " +
        "relaunch or engine rebuild in LIVE (press Start again then).",
    );
  });

  it("DEMO: only an engine rebuild brings it back; a relaunch clears it", () => {
    setItems([row("KILL_SWITCH_CLEARED_API", {
      via: "control_start", stored_kill_row_unchanged: true, mode: "DEMO",
    })]);
    render(<DecisionFeed />);
    expect(onlyRow().detail).toBe(
      LEFT + "if a kill for DEMO is saved there, it comes back at the next " +
        "engine rebuild in DEMO (press Start again then); a relaunch in DEMO " +
        "clears it.",
    );
  });

  it("no mode on the row: the mode it was pressed in, never 'this mode'", () => {
    setItems([row("KILL_SWITCH_CLEARED_API", {
      via: "control_start", stored_kill_row_unchanged: true,
    })]);
    render(<DecisionFeed />);
    const d = onlyRow().detail ?? "";
    expect(d).toContain("the mode it was pressed in");
    expect(d).not.toContain("this mode");
  });
});

describe("DecisionFeed — the data-feed rows name the stream (CG1)", () => {
  const NOTE =
    "None of the 18 core symbols has a 5-minute bar from the websocket stream " +
    "that ended in the last 10 minutes of market hours. The REST poll is " +
    "refilling 18 of them whenever they have no bar that ended in the last 10 " +
    "minutes, so the strategies are reading REST bars for those symbols (up to " +
    "about 15 minutes old) until the stream delivers again.";

  it("a stopped stream: the row says so and shows its note, not the REST stamp", () => {
    setItems([row("DATA_FEED_DEGRADED", {
      bar_age_s: 37, data_source: "live", core_bar_age_s: 640,
      core_stream_stopped: true, core_symbols_rest_rescued: 18, note: NOTE,
    })]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe("Market-data feed degraded — the websocket stream stopped");
    expect(r.detail).toBe(NOTE);
    expect(r.detail).not.toContain("last real bar 37s old");
  });

  it("a stopped stream with no note: the stream's own age", () => {
    setItems([row("DATA_FEED_DEGRADED", {
      bar_age_s: 37, core_bar_age_s: 640, core_stream_stopped: true,
    })]);
    render(<DecisionFeed />);
    expect(onlyRow().detail).toBe("newest core bar from the stream ended 640s ago");
  });

  it("control: a stale broker stamp (stream not the cause) keeps the bar age", () => {
    setItems([row("DATA_FEED_DEGRADED", { bar_age_s: 900, core_stream_stopped: false })]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe("Market-data feed degraded");
    expect(r.detail).toBe("last real bar 900s old");
  });

  it("a recovery written after the close shows that the stream was not judged", () => {
    const n =
      "The websocket stream is only judged in market hours (from 10 minutes " +
      "after the open), so this row does not say whether it is delivering. " +
      "The newest core bar from the stream ended 18650 s ago.";
    setItems([row("DATA_FEED_RECOVERED", { core_stream_stopped: null, note: n })]);
    render(<DecisionFeed />);
    expect(onlyRow().detail).toBe(n);
  });
});

describe("DecisionFeed — failed mode switches reach the feed", () => {
  it("a failed switch that was reverted", () => {
    // P.103 round 22 — the row now says "back on" only with revert_ok true.
    setItems([row("MODE_SWITCH_FAILED", {
      old_mode: "PAPER", attempted_mode: "LIVE", reason: "rebuild_failed", revert_ok: true,
    })]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe("Mode switch to LIVE failed — back on PAPER");
    expect(r.detail).toBe("rebuild_failed");
  });

  it("a failed switch whose switch back failed too: nothing is trading", () => {
    setItems([row("MODE_SWITCH_REVERT_FAILED", {
      old_mode: "PAPER", attempted_mode: "LIVE", reason: "rebuild_failed", mode: "PAPER",
    })]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe(
      "Mode switch to LIVE failed and PAPER could not be rebuilt — nothing is trading",
    );
    // P.103 round 22 — the detail now says what is down (see review22).
    expect(r.detail).toMatch(/^rebuild_failed · relaunch the app now: KILL and the daily-loss breaker are down/);
  });
});
