/**
 * P.101 review 20 — LIVE DECISIONS: a Start that lifted the kill but could
 * not read or update the saved kill (KILL_SWITCH_CLEARED_API with
 * `stored_kill_row_unchanged`) says so, instead of "cleared" alone: a kill
 * saved there for this mode comes back at the next relaunch or engine
 * rebuild in this mode.
 *
 * Tests named "control" pass on the pre-round-20 DecisionFeed.tsx too; every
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

const CLEARED = "Kill switch cleared — trading resumed by operator";

describe("DecisionFeed — a Start that left the saved kill (review 20)", () => {
  // P.103 (KR1) — updated: the detail names the mode the Start was pressed
  // in (LIVE here) instead of "this mode" (the feed is not filtered by mode).
  it("says the saved kill was left as it is and comes back", () => {
    setItems([
      {
        id: 1,
        ts: "2026-09-21T14:00:00",
        action: "KILL_SWITCH_CLEARED_API",
        user: "operator",
        payload: { via: "control_start", stored_kill_row_unchanged: true, mode: "LIVE" },
      },
    ]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe(CLEARED);
    expect(r.detail).toBe(
      "The saved kill could not be read or updated and was left as it is: " +
        "if a kill for LIVE is saved there, it comes back at the next " +
        "relaunch or engine rebuild in LIVE (press Start again then).",
    );
  });

  it("control: a plain Start shows no detail", () => {
    setItems([
      {
        id: 2,
        ts: "2026-09-21T14:00:00",
        action: "KILL_SWITCH_CLEARED_API",
        user: "operator",
        payload: { via: "control_start" },
      },
    ]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe(CLEARED);
    expect(r.detail ?? "").toBe("");
  });
});
