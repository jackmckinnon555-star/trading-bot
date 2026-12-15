/**
 * P.101 review 12 — LIVE DECISIONS rows for a saved sleeve value held at 0.
 *
 * On a relaunch or mode switch the backend holds a strategy at 0 when its
 * saved operator lock (SLEEVE_LOCK_UNUSABLE_ON_REWIRE) or the weekly
 * reallocator's saved cut (SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE) is not a
 * usable number. Neither action matched a RELEVANT_PREFIXES entry before, so
 * the hold never appeared in the feed.
 *
 * P.101 review 13 — the two render tests pin the rows' new detail texts
 * (the Strategy Lab slider for a held lock; the next weekly reallocation,
 * which re-derives or drops a held cut, and a throttle recovery).
 *
 * P.101 review 14 — the two render tests pin the rows' detail texts again,
 * whole: a held lock ends with the Strategy Lab slider (a new lock) or an
 * unlock; a held cut is re-derived by the next weekly reallocation only
 * when it sizes the strategy, else it stays at 0% until the next relaunch,
 * and a drawdown-throttle recovery can also change it. Round 13's texts are
 * asserted absent.
 *
 * P.101 review 15 — the two render tests pin the rows' detail texts again,
 * whole: a held lock names the Strategy Lab slider (a new lock) only — the
 * app has no unlock control, and an unlock through the API ends the hold
 * only depending on the saved pre-lock sleeve, which the backend's note
 * qualifies; a held cut is re-derived by a weekly reallocation that sizes
 * the strategy, at 0% until then, and a drawdown-throttle recovery can also
 * change it (no promise about the next relaunch: LIVE's long-only posture can
 * keep the 0). Round 14's texts are asserted absent.
 *
 * P.101 review 16 — the held-cut render test pins the row's detail again,
 * whole: a weekly reallocation that sizes the strategy re-derives the cut;
 * one that stops sizing it lets it return to its design sleeve at the next
 * relaunch (a LIVE long-only exclusion keeps it at 0%); a drawdown-throttle
 * recovery can also change it. Round 15's "until then it stays at 0%" said
 * the hold lasts until a reallocation that sizes it, which is not so for a
 * strategy the reallocator stops sizing; it is asserted absent. The held-lock
 * test is unchanged.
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

import { DecisionFeed, RELEVANT_PREFIXES } from "./DecisionFeed";

function setItems(items: AuditItem[]) {
  mockReturn = { data: { items }, error: null, isLoading: false };
}

const LOCK = "SLEEVE_LOCK_UNUSABLE_ON_REWIRE";
const TARGET = "SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE";

function row(id: number, action: string, payload: Record<string, unknown>): AuditItem {
  return { id, ts: "2026-09-20T14:00:00", action, user: "system", payload };
}

/** The glyph cell of the feed row whose headline matches `re`. */
function glyphOf(re: RegExp): string | null {
  const li = screen.getByText(re).closest("li");
  expect(li).not.toBeNull();
  return li!.children[1]?.textContent ?? null;
}

beforeEach(() => {
  try {
    localStorage.clear();
  } catch {
    /* ignore */
  }
  setItems([]);
});

describe("DecisionFeed — P.101 review 12 sleeve holds", () => {
  it.each([LOCK, TARGET])("%s passes the RELEVANT_PREFIXES filter", (action) => {
    expect(RELEVANT_PREFIXES.some((p) => action.startsWith(p))).toBe(true);
  });

  it("renders an unusable saved lock held at 0% with the warning glyph", () => {
    setItems([
      row(1, LOCK, {
        strategy_id: "RSI2_REVERSION",
        raw: "nan",
        applied_pct: 0.0,
      }),
    ]);
    render(<DecisionFeed />);
    const re = /RSI2_REVERSION held at 0% — its saved sleeve lock is not a usable number/;
    expect(screen.getByText(re)).toBeInTheDocument();
    expect(glyphOf(re)).toBe("⚠");
    // P.101 review 13 — the detail points at the Strategy Lab slider (a new
    // lock); round 12 said "Lock or unlock the strategy".
    // P.101 review 14 — updated: the slider's new lock ends the hold, and an
    // unlock also ends it (it releases the 0 lock the relaunch saved in the
    // bad value's place); round 13's text named the slider only.
    // P.101 review 15 — updated: the slider only, as the whole detail. The
    // app has no unlock control, and an API unlock ends the hold only
    // depending on the saved pre-lock sleeve (the backend's note says so), so
    // round 14's "; an unlock also ends it." is gone and no unlock is named.
    expect(
      screen.getByText("Set its sleeve with the Strategy Lab slider (a new lock) to end the hold."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/an unlock also ends it/)).toBeNull();
    expect(screen.queryByText(/unlock/i)).toBeNull();
    expect(
      screen.queryByText("Set its sleeve with the Strategy Lab slider (that saves a new lock)."),
    ).toBeNull();
    expect(screen.queryByText(/Lock or unlock the strategy/)).toBeNull();
  });

  it("renders an unusable reallocator cut held at 0% with the warning glyph", () => {
    setItems([
      row(2, TARGET, {
        strategy_id: "MOMENTUM_BREAKOUT",
        raw: "'x'",
        applied_pct: 0.0,
      }),
    ]);
    render(<DecisionFeed />);
    const re = /MOMENTUM_BREAKOUT held at 0% — its saved reallocator cut is not a usable number/;
    expect(screen.getByText(re)).toBeInTheDocument();
    expect(glyphOf(re)).toBe("⚠");
    // P.101 review 13 — a drawdown-throttle recovery can change the cut too
    // (round 12: "The weekly reallocation re-derives it.").
    // P.101 review 14 — updated: the next weekly reallocation re-derives the
    // cut only when it sizes this strategy; dropping it does not raise the
    // strategy, which then stays at 0% until the next relaunch (round 13
    // said "re-derives the cut (or drops it)").
    // P.101 review 15 — updated: "A weekly reallocation that sizes this
    // strategy re-derives the cut; until then it stays at 0%." A strategy
    // the reallocator stops sizing returns to its design sleeve at the next
    // relaunch unless LIVE's long-only posture excluded it (the backend's note
    // says so), so round 14's "stays at 0% until the next relaunch" is gone.
    // P.101 review 16 — updated: the row now says so too: "...re-derives the
    // cut; one that stops sizing it lets it return to its design sleeve at
    // the next relaunch (a LIVE long-only exclusion keeps it at 0%). ..."
    // Round 15's "until then it stays at 0%" is gone.
    expect(
      screen.getByText(
        "A weekly reallocation that sizes this strategy re-derives the cut; one that stops sizing it lets it return to its design sleeve at the next relaunch (a LIVE long-only exclusion keeps it at 0%). A drawdown-throttle recovery can also change it.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/until then it stays at 0%/)).toBeNull();
    expect(screen.queryByText(/until the next relaunch/)).toBeNull();
    expect(screen.queryByText(/The next weekly reallocation/)).toBeNull();
    expect(screen.queryByText(/re-derives the cut \(or drops it\)/)).toBeNull();
    expect(screen.queryByText(/The weekly reallocation re-derives it/)).toBeNull();
  });

  it("renders both rows together, and a missing strategy id says so", () => {
    setItems([
      row(3, LOCK, { strategy_id: "RSI2_REVERSION", raw: "1.5", applied_pct: 0.0 }),
      row(4, TARGET, { raw: "None", applied_pct: 0.0 }),
    ]);
    render(<DecisionFeed />);
    expect(screen.getAllByText(/held at 0%/)).toHaveLength(2);
    expect(glyphOf(/RSI2_REVERSION held at 0%/)).toBe("⚠");
    const unnamed = /\(unnamed strategy\) held at 0% — its saved reallocator cut/;
    expect(screen.getByText(unnamed)).toBeInTheDocument();
    expect(glyphOf(unnamed)).toBe("⚠");
  });
});
