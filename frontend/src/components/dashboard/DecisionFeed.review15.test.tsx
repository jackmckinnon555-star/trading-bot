/**
 * P.101 review 15 — LIVE DECISIONS rows: the re-applied drawdown tier, the
 * incomplete kill (KILL_SWITCH_INCOMPLETE) and the two sleeve holds.
 *
 * - DRAWDOWN_TIER_REAPPLIED (new): an active drawdown-throttle tier re-applied
 *   to the strategies a relaunch or soft_restart rebuilt. Headline "Drawdown
 *   tier <level> re-applied after a restart", detail "N strategies cut back
 *   to the tier's size" (singular "1 strategy"). Before round 15 it fell to
 *   the generic "System event: ..." row.
 * - Incomplete kill: `residual_entries_uncancelled` (new: an unfilled entry
 *   order of this install whose cancel did not land) adds "an unfilled entry
 *   order could not be cancelled and may still fill" and the
 *   " (including its open orders)" clause. Round 14's
 *   `residual_entries_partially_filled` is gone: it no longer adds the
 *   "part of an entry order may still be working" bit or the clause.
 * - Shares an entry filled after the kill settled it: "filled", not
 *   "bought" (a short entry sells), and "entries ... them" when
 *   `pending_entries_rest_filled` is above 1, in the counted and the generic
 *   form.
 * - Sleeve holds: a held lock's detail is "Set its sleeve with the Strategy
 *   Lab slider (a new lock) to end the hold." (round 14 added "; an unlock
 *   also ends it", but the app has no unlock control and an unlock ends it
 *   only depending on the saved pre-lock sleeve); a held cut's detail is "A
 *   weekly reallocation that sizes this strategy re-derives the cut; until
 *   then it stays at 0%. A drawdown-throttle recovery can also change it."
 *
 * Tests named "control" pass on the pre-round-15 DecisionFeed.tsx too; every
 * other test fails there and passes now.
 *
 * P.101 review 16 — updated pins (the text above is kept as the history it
 * describes; each updated test fails on the pre-round-16 DecisionFeed.tsx
 * and passes now):
 * - `residual_entries_partially_filled` is counted again (a partly filled
 *   entry order of this install with no open trade, left working) and adds
 *   its own bit, "a partly filled entry order with no open trade was left
 *   working", with the open-orders clause; still not the rest bit. Round
 *   15's pin that it added nothing is replaced by the round-16 row.
 * - the rest-filled shares are measured against the close the kill sent for
 *   the trade: "N share(s) an entry filled beyond the kill's close was/were
 *   not closed", "N shares R entries filled beyond the kill's closes were
 *   not closed" (the entry count named); generic "an entry filled beyond the
 *   kill's close; not closed" / "entries filled beyond the kill's closes; not
 *   closed". Round 15: "after the kill settled it/them" ("filled more after"
 *   in the generic form).
 * - the held-cut detail: "A weekly reallocation that sizes this strategy
 *   re-derives the cut; one that stops sizing it lets it return to its
 *   design sleeve at the next relaunch (a LIVE long-only exclusion keeps it
 *   at 0%). A drawdown-throttle recovery can also change it." Round 15's
 *   "until then it stays at 0%" is gone.
 * The re-applied-tier tests, the uncancelled tests, the held-lock test and
 * the control are unchanged.
 *
 * P.101 review 17 — updated pins (the text above is kept as the history it
 * describes; each updated test fails on the pre-round-17 DecisionFeed.tsx
 * and passes now):
 * - `residual_entries_uncancelled`: "an unfilled entry order was not
 *   confirmed cancelled and may still fill" (a cancel the broker accepted can
 *   leave the order working), and counted: 2+ read "N unfilled entry orders
 *   were not confirmed cancelled and may still fill". Round 15/16 said "an
 *   unfilled entry order could not be cancelled and may still fill" whatever
 *   the count.
 * - the rest-filled shares are measured against what was closed for the
 *   trade: "N share(s) an entry filled beyond what was closed for its trade
 *   was/were not closed", "N shares R entries filled beyond what was closed
 *   for their trades were not closed"; generic "an entry filled beyond what
 *   was closed for its trade; not closed" / "entries filled beyond what was
 *   closed for their trades; not closed". Round 16 said "beyond the kill's
 *   close(s)" (its trade's legs or another path may have closed it).
 * The re-applied-tier tests, the partly-filled test, the sleeve-hold tests
 * and the control are unchanged.
 *
 * P.101 review 19 — updated pin (the text above is kept as the history it
 * describes; the updated test fails on the pre-round-19 DecisionFeed.tsx and
 * passes now):
 * - `residual_entries_partially_filled`: "a partly filled entry order with no
 *   open trade may still be working" (round 16-18: "... was left working").
 *   The kill now cancels such an entry after its closes and counts one whose
 *   cancel did not end it, or that last read working before a read failed,
 *   so "left working" no longer describes it. Still its own bit (not the
 *   rest bit) and the open-orders clause.
 * Every other test is unchanged.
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

function row(id: number, action: string, user: string, payload: Record<string, unknown>): AuditItem {
  return { id, ts: "2026-09-21T14:00:00", action, user, payload };
}

/** The [glyph, headline, detail] of the one rendered row. */
function onlyRow(): { glyph: string; headline: string; detail: string | null } {
  const items = screen.getAllByRole("listitem");
  expect(items).toHaveLength(1);
  const li = items[0]!;
  const text = li.children[2];
  return {
    glyph: li.children[1]?.textContent ?? "",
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

const REAPPLIED = "DRAWDOWN_TIER_REAPPLIED";

describe("DecisionFeed — P.101 review 15 re-applied drawdown tier", () => {
  it("two strategies cut: the tier's name and '2 strategies cut back to the tier's size'", () => {
    setItems([
      row(1, REAPPLIED, "system", {
        level: "DRAWDOWN_THROTTLE_50PCT",
        mode: "LIVE",
        sleeve_multiplier: 0.5,
        cuts: {
          STRAT_A: { before: 0.06, after: 0.04 },
          STRAT_B: { before: 0.08, after: 0.04 },
        },
      }),
    ]);
    const { container } = render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe("Drawdown tier DRAWDOWN_THROTTLE_50PCT re-applied after a restart");
    expect(r.detail).toBe("2 strategies cut back to the tier's size");
    expect(r.glyph).toBe("↓");
    expect(container.textContent ?? "").not.toMatch(/System event/);
  });

  it("one strategy cut under the kill tier: '1 strategy cut back to the tier's size'", () => {
    setItems([
      row(2, REAPPLIED, "system", {
        level: "DRAWDOWN_KILL",
        mode: "LIVE",
        sleeve_multiplier: 0,
        cuts: { MOMENTUM_BREAKOUT: { before: 0.05, after: 0 } },
      }),
    ]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe("Drawdown tier DRAWDOWN_KILL re-applied after a restart");
    expect(r.detail).toBe("1 strategy cut back to the tier's size");
    expect(r.detail).not.toMatch(/strategies/);
  });

  it.each([
    ["missing", undefined],
    ["empty", {}],
    ["not an object", "x"],
  ])("cuts %s: the headline alone, no detail", (_label, cuts) => {
    const payload: Record<string, unknown> = { level: "DRAWDOWN_THROTTLE_25PCT", mode: "PAPER" };
    if (cuts !== undefined) payload.cuts = cuts;
    setItems([row(3, REAPPLIED, "system", payload)]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe("Drawdown tier DRAWDOWN_THROTTLE_25PCT re-applied after a restart");
    expect(r.detail).toBeNull();
  });
});

const INCOMPLETE = "KILL_SWITCH_INCOMPLETE";
const REST = "part of an entry order may still be working";
// P.101 review 17 — updated: "was not confirmed cancelled" (round 15/16:
// "could not be cancelled"), and counted (UNCANCELLED_2).
const UNCANCELLED = "an unfilled entry order was not confirmed cancelled and may still fill";
const UNCANCELLED_2 = "2 unfilled entry orders were not confirmed cancelled and may still fill";
// P.101 review 16 — a partly filled entry order of this install with no open
// trade, counted again and left working.
// P.101 review 19 — updated: "may still be working" (round 16-18: "was left
// working"); its cancel may not have ended it.
const PARTIAL = "a partly filled entry order with no open trade may still be working";
const TAIL = "— check OPEN POSITIONS and your broker";
const ORDERS = " (including its open orders)";

/** Render one incomplete-kill row; its detail, checked for OPEN ORDERS page-wide. */
function renderKill(payload: Record<string, unknown>): string {
  setItems([row(10, INCOMPLETE, "operator", payload)]);
  const { container } = render(<DecisionFeed />);
  expect(container.textContent ?? "").not.toMatch(/OPEN ORDERS/);
  const r = onlyRow();
  expect(r.headline).toBe("Kill engaged — but NOT confirmed flat");
  expect(r.detail).toBeTruthy();
  return r.detail!;
}

describe("DecisionFeed — P.101 review 15 incomplete kill", () => {
  // P.101 review 17 — updated: "was not confirmed cancelled" (round 15/16:
  // "could not be cancelled"); still the open-orders clause.
  it("an unfilled entry the kill did not confirm cancelled: its bit and the open-orders clause", () => {
    const d = renderKill({ unverified: 1, residual_entries_uncancelled: 1 });
    expect(d).toBe(`1 unconfirmed · ${UNCANCELLED} ${TAIL}${ORDERS}`);
    expect(d).not.toContain(REST);
    expect(d).not.toMatch(/could not be cancelled/);
  });

  // P.101 review 17 — updated: the bit follows its count, so two uncancelled
  // entries read "2 unfilled entry orders were not confirmed cancelled and
  // may still fill" (round 15/16: the singular "an unfilled entry order could
  // not be cancelled" for any count); still after the rest bit, the
  // open-orders clause once.
  it("the uncancelled bit (counted: 2) follows the rest bit; the open-orders clause appears once", () => {
    const d = renderKill({
      unverified: 3,
      pending_entries_rest_working: 1,
      residual_entries_uncancelled: 2,
    });
    expect(d).toBe(`3 unconfirmed · ${REST} · ${UNCANCELLED_2} ${TAIL}${ORDERS}`);
    expect(d).not.toContain(UNCANCELLED);
    expect(d.split(ORDERS)).toHaveLength(2);
  });

  // P.101 review 16 — updated: round 16 counts the field again and the row
  // gives it its own bit (not the rest bit) and the open-orders clause, as
  // its rest may still fill. Round 15: no bit and no clause ("round 14's
  // residual_entries_partially_filled no longer adds the rest bit or the
  // clause").
  // P.101 review 19 — updated: the bit says "may still be working" (round
  // 16-18: "was left working"); still its own bit and the clause.
  it("residual_entries_partially_filled adds its own bit (not the rest bit) and the clause", () => {
    const d = renderKill({ unverified: 1, residual_entries_partially_filled: 1 });
    expect(d).toBe(`1 unconfirmed · ${PARTIAL} ${TAIL}${ORDERS}`);
    expect(d).not.toContain(REST);
    expect(d).not.toMatch(/left working/);
    expect(d.split(ORDERS)).toHaveLength(2);
  });

  // P.101 review 16 — updated: "beyond the kill's close" (round 15: "after
  // the kill settled it"); still 'filled', 'an entry', 'was'.
  // P.101 review 17 — updated: "beyond what was closed for its trade" (round
  // 16: "beyond the kill's close"); still 'filled', 'an entry', 'was'.
  it("1 share one entry filled beyond what was closed for its trade: 'filled', 'an entry', 'its trade', 'was'", () => {
    const d = renderKill({
      unverified: 1,
      pending_entries_rest_filled: 1,
      pending_entries_rest_filled_shares: 1,
    });
    expect(d).toBe(
      `1 unconfirmed · 1 share an entry filled beyond what was closed for its trade was not closed ${TAIL}`,
    );
    expect(d).not.toMatch(/bought|settled|the kill's close/);
    expect(d).not.toContain(ORDERS);
  });

  // P.101 review 16 — updated: "5 shares 2 entries filled beyond the kill's
  // closes" (round 15: "5 shares entries filled after the kill settled
  // them"); the entry count is named.
  // P.101 review 17 — updated: "... beyond what was closed for their trades"
  // (round 16: "beyond the kill's closes"); the entry count is still named.
  it("5 shares two entries filled beyond what was closed for their trades: '2 entries', 'their trades', 'were'", () => {
    const d = renderKill({
      unverified: 2,
      pending_entries_rest_filled: 2,
      pending_entries_rest_filled_shares: 5,
    });
    expect(d).toBe(
      `2 unconfirmed · 5 shares 2 entries filled beyond what was closed for their trades were not closed ${TAIL}`,
    );
    expect(d).not.toMatch(/bought|an entry|its trade|settled|the kill's close/);
  });

  // P.101 review 16 — updated: "beyond the kill's close".
  // P.101 review 17 — updated: "beyond what was closed for its trade".
  it("3 shares one entry filled: singular entry, plural shares", () => {
    const d = renderKill({
      unverified: 1,
      pending_entries_rest_filled: 1,
      pending_entries_rest_filled_shares: 3,
    });
    expect(d).toBe(
      `1 unconfirmed · 3 shares an entry filled beyond what was closed for its trade were not closed ${TAIL}`,
    );
  });

  // P.101 review 16 — updated: "filled beyond the kill's close(s)" (round 15:
  // "filled more after the kill settled it/them").
  // P.101 review 17 — updated: "filled beyond what was closed for its trade /
  // their trades" (round 16: "beyond the kill's close(s)").
  it.each([
    ["one entry", 1, "an entry filled beyond what was closed for its trade; not closed"],
    ["two entries", 2, "entries filled beyond what was closed for their trades; not closed"],
  ])("no share count, %s: the generic form says 'filled'", (_label, rows, bit) => {
    const d = renderKill({ unverified: rows, pending_entries_rest_filled: rows });
    expect(d).toBe(`${rows} unconfirmed · ${bit} ${TAIL}`);
    expect(d).not.toMatch(/bought|settled|the kill's close/);
  });

  it("control — no entry field set (zeros included): no entry bit, no open-orders clause", () => {
    const d = renderKill({
      unverified: 2,
      timeouts: 1,
      not_attempted: 1,
      budget_expired: true,
      pending_entries_breaker_refused: 0,
      pending_entries_rest_working: 0,
      residual_entries_uncancelled: 0,
      pending_entries_rest_filled: 0,
      pending_entries_rest_filled_shares: 0,
    });
    expect(d).toBe(`2 unconfirmed · 1 timed out · 1 not attempted · budget expired ${TAIL}`);
    expect(d).not.toMatch(/entry|open orders/);
  });
});

const LOCK = "SLEEVE_LOCK_UNUSABLE_ON_REWIRE";
const TARGET = "SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE";

describe("DecisionFeed — P.101 review 15 sleeve holds", () => {
  it("a held lock: the Strategy Lab slider ends the hold (no unlock claim)", () => {
    setItems([row(20, LOCK, "system", { strategy_id: "RSI2_REVERSION", raw: "nan", applied_pct: 0.0 })]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toMatch(
      /RSI2_REVERSION held at 0% — its saved sleeve lock is not a usable number/,
    );
    expect(r.detail).toBe("Set its sleeve with the Strategy Lab slider (a new lock) to end the hold.");
    expect(r.detail).not.toMatch(/unlock/);
  });

  // P.101 review 16 — updated: one the reallocator stops sizing returns to
  // its design sleeve at the next relaunch (a LIVE long-only exclusion keeps
  // it at 0%); round 15's "until then it stays at 0%" is gone.
  it("a held cut: a reallocation that sizes it re-derives the cut; one that stops sizing it returns to design at the next relaunch", () => {
    setItems([
      row(21, TARGET, "system", { strategy_id: "MOMENTUM_BREAKOUT", raw: "'x'", applied_pct: 0.0 }),
    ]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toMatch(
      /MOMENTUM_BREAKOUT held at 0% — its saved reallocator cut is not a usable number/,
    );
    expect(r.detail).toBe(
      "A weekly reallocation that sizes this strategy re-derives the cut; one that stops sizing it lets it return to its design sleeve at the next relaunch (a LIVE long-only exclusion keeps it at 0%). A drawdown-throttle recovery can also change it.",
    );
    expect(r.detail).not.toMatch(/until then it stays at 0%|until the next relaunch/);
  });
});
