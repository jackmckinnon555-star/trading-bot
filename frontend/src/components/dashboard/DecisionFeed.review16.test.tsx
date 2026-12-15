/**
 * P.101 review 16 — LIVE DECISIONS rows: the incomplete kill
 * (KILL_SWITCH_INCOMPLETE), the re-applied drawdown tier with no level, and
 * the held reallocator cut.
 *
 * - Incomplete kill, three new fields:
 *   `residual_entries_partially_filled` (a partly filled entry order of this
 *   install with no open trade, left working) adds "a partly filled entry
 *   order with no open trade was left working" and the
 *   " (including its open orders)" clause; `residual_entries_filled_unowned`
 *   (an entry order that filled before the kill could cancel it, with no
 *   open trade) adds "an entry order filled with no open trade (not closed by
 *   the kill)" and no clause (nothing is left working); `open_orders_unread`
 *   (the kill could not read the open-order list) adds "the open-order list
 *   could not be read" and the clause. Round 15 showed none of them (round 14
 *   had shown the partly filled one as "part of an entry order may still be
 *   working").
 * - Shares an entry filled beyond the close the kill sent (measured after the
 *   closes now, not after the kill "settled" the entry): "<n> share(s) an
 *   entry filled beyond the kill's close was/were not closed", with R entries
 *   "<n> shares R entries filled beyond the kill's closes were not closed";
 *   with no share count "an entry filled beyond the kill's close; not closed"
 *   / "entries filled beyond the kill's closes; not closed". Round 15 said
 *   "... filled after the kill settled it/them ...".
 * - DRAWDOWN_TIER_REAPPLIED with no level: "Drawdown tier re-applied after a
 *   restart" (round 15 left a double space where the level goes).
 * - SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE: the detail says a reallocation
 *   that stops sizing the strategy lets it return to its design sleeve at the
 *   next relaunch (a LIVE long-only exclusion keeps it at 0%); round 15 said
 *   "until then it stays at 0%".
 *
 * Tests named "control" pass on the pre-round-16 DecisionFeed.tsx too; every
 * other test fails there and passes now.
 *
 * P.101 review 17 — updated pins (the text above is kept as the history it
 * describes; each updated test fails on the pre-round-17 DecisionFeed.tsx
 * and passes now):
 * - `residual_entries_uncancelled`: "an unfilled entry order was not
 *   confirmed cancelled and may still fill" (round 16: "could not be
 *   cancelled"); a cancel the broker accepted can leave the order working.
 * - the residual bits follow their counts: `residual_entries_filled_unowned`
 *   of 2 reads "2 entry orders filled with no open trade (not closed by the
 *   kill)" (round 16: the singular "an entry order filled ..." for any
 *   count).
 * - the rest-filled shares are measured against what was closed for the
 *   trade (its legs or another path may have closed it, not the kill): "N
 *   share(s) an entry filled beyond what was closed for its trade was/were
 *   not closed", "N shares R entries filled beyond what was closed for their
 *   trades were not closed"; generic "an entry filled beyond what was closed
 *   for its trade; not closed" / "entries filled beyond what was closed for
 *   their trades; not closed". Round 16: "beyond the kill's close(s)".
 * - the incomplete-kill control also sets round 17's fields
 *   (`pending_entries_unfilled_uncancelled`, `residual_entries_unread`,
 *   `entry_fills_unread`) at 0; it still passes on both.
 *
 * P.101 review 19 — updated pins (the text above is kept as the history it
 * describes; each updated test fails on the pre-round-19 DecisionFeed.tsx and
 * passes now):
 * - `residual_entries_partially_filled`: "a partly filled entry order with no
 *   open trade may still be working" (round 16-18: "... was left working").
 *   The kill now cancels such an entry after its closes and counts one whose
 *   cancel did not end it, or that last read working before a read failed,
 *   so "left working" no longer describes it. Still the open-orders clause,
 *   and in the all-of-them test still second, after the uncancelled bit.
 *   The single-field test's name says "may still be working" (round 16-18:
 *   "left working").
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

const INCOMPLETE = "KILL_SWITCH_INCOMPLETE";
// P.101 review 17 — updated: "was not confirmed cancelled" (round 16: "could
// not be cancelled").
const UNCANCELLED = "an unfilled entry order was not confirmed cancelled and may still fill";
// P.101 review 19 — updated: "may still be working" (round 16-18: "was left
// working"); its cancel may not have ended it.
const PARTIAL = "a partly filled entry order with no open trade may still be working";
const UNOWNED ="an entry order filled with no open trade (not closed by the kill)";
// P.101 review 17 — the counted form of UNOWNED.
const UNOWNED_2 = "2 entry orders filled with no open trade (not closed by the kill)";
const UNREAD = "the open-order list could not be read";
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

describe("DecisionFeed — P.101 review 16 incomplete kill: entry orders of no open trade", () => {
  // P.101 review 19 — updated: the bit says "may still be working" (round
  // 16-18: "was left working"; the test name said "left working" too).
  it("a partly filled entry of no open trade that may still be working: its bit and the open-orders clause", () => {
    const d = renderKill({ unverified: 1, residual_entries_partially_filled: 1 });
    expect(d).toBe(`1 unconfirmed · ${PARTIAL} ${TAIL}${ORDERS}`);
    expect(d).not.toMatch(/part of an entry order may still be working/);
    expect(d).not.toMatch(/left working/);
  });

  it("an entry filled before the kill could cancel it, no open trade: its bit, no open-orders clause", () => {
    const d = renderKill({ unverified: 1, residual_entries_filled_unowned: 1 });
    expect(d).toBe(`1 unconfirmed · ${UNOWNED} ${TAIL}`);
    expect(d).not.toContain(ORDERS);
  });

  it("the open-order list could not be read: its bit and the open-orders clause", () => {
    const d = renderKill({ unverified: 1, open_orders_unread: 1 });
    expect(d).toBe(`1 unconfirmed · ${UNREAD} ${TAIL}${ORDERS}`);
  });

  // P.101 review 17 — updated: the uncancelled bit says "was not confirmed
  // cancelled" (round 16: "could not be cancelled"); order and the single
  // open-orders clause unchanged.
  // P.101 review 19 — updated: the partial bit says "may still be working"
  // (round 16-18: "was left working"); order and the clause unchanged.
  it("all of them with an uncancelled entry: in order, the open-orders clause once", () => {
    const d = renderKill({
      unverified: 4,
      residual_entries_uncancelled: 1,
      residual_entries_partially_filled: 1,
      residual_entries_filled_unowned: 1,
      open_orders_unread: 1,
    });
    expect(d).toBe(`4 unconfirmed · ${UNCANCELLED} · ${PARTIAL} · ${UNOWNED} · ${UNREAD} ${TAIL}${ORDERS}`);
    expect(d).not.toMatch(/could not be cancelled/);
    expect(d).not.toMatch(/left working/);
    expect(d.split(ORDERS)).toHaveLength(2);
  });

  // P.101 review 17 — updated: residual_entries_filled_unowned is 2 here, and
  // the bit now follows its count: "2 entry orders filled with no open trade
  // (not closed by the kill)" (round 16: "an entry order filled ..." for any
  // count). The clause still comes from the unread list alone.
  it("two unowned filled entries next to an unread order list: the counted bit; the clause comes from the unread list", () => {
    const d = renderKill({ unverified: 2, residual_entries_filled_unowned: 2, open_orders_unread: 1 });
    expect(d).toBe(`2 unconfirmed · ${UNOWNED_2} · ${UNREAD} ${TAIL}${ORDERS}`);
    expect(d).not.toContain(UNOWNED);
    expect(d.split(ORDERS)).toHaveLength(2);
  });
});

// P.101 review 17 — updated: the shares are measured against what was
// closed for the trade (its legs or another path may have closed it, not the
// kill); round 16 named "the kill's close(s)".
describe("DecisionFeed — P.101 review 16 incomplete kill: shares beyond what was closed for the trade", () => {
  it.each([
    ["1 share, one entry", 1, 1, "1 share an entry filled beyond what was closed for its trade was not closed"],
    ["3 shares, one entry", 3, 1, "3 shares an entry filled beyond what was closed for its trade were not closed"],
    ["5 shares, two entries", 5, 2, "5 shares 2 entries filled beyond what was closed for their trades were not closed"],
    ["7 shares, three entries", 7, 3, "7 shares 3 entries filled beyond what was closed for their trades were not closed"],
  ])("%s: the counted form names what was closed for its trade / their trades", (_label, shares, rows, bit) => {
    const d = renderKill({
      unverified: rows,
      pending_entries_rest_filled: rows,
      pending_entries_rest_filled_shares: shares,
    });
    expect(d).toBe(`${rows} unconfirmed · ${bit} ${TAIL}`);
    expect(d).not.toMatch(/settled|the kill's close/);
    expect(d).not.toContain(ORDERS);
  });

  it.each([
    ["one entry", 1, "an entry filled beyond what was closed for its trade; not closed"],
    ["two entries", 2, "entries filled beyond what was closed for their trades; not closed"],
  ])("no share count, %s: the generic form", (_label, rows, bit) => {
    const d = renderKill({ unverified: rows, pending_entries_rest_filled: rows });
    expect(d).toBe(`${rows} unconfirmed · ${bit} ${TAIL}`);
    expect(d).not.toMatch(/settled|the kill's close/);
  });

  // P.101 review 17 — control, extended: round 17's fields at 0 too.
  it("control — no entry field set (the new ones at 0 included): no entry bit, no open-orders clause", () => {
    const d = renderKill({
      unverified: 2,
      timeouts: 1,
      not_attempted: 1,
      budget_expired: true,
      pending_entries_breaker_refused: 0,
      pending_entries_rest_working: 0,
      residual_entries_uncancelled: 0,
      residual_entries_partially_filled: 0,
      residual_entries_filled_unowned: 0,
      open_orders_unread: 0,
      pending_entries_rest_filled: 0,
      pending_entries_rest_filled_shares: 0,
      pending_entries_unfilled_uncancelled: 0,
      residual_entries_unread: 0,
      entry_fills_unread: 0,
    });
    expect(d).toBe(`2 unconfirmed · 1 timed out · 1 not attempted · budget expired ${TAIL}`);
    expect(d).not.toMatch(/entry|open orders|open-order/);
  });
});

const REAPPLIED = "DRAWDOWN_TIER_REAPPLIED";

describe("DecisionFeed — P.101 review 16 re-applied drawdown tier", () => {
  it.each([
    ["missing", undefined],
    ["null", null],
    ["empty", ""],
  ])("level %s: 'Drawdown tier re-applied after a restart', no double space", (_label, level) => {
    const payload: Record<string, unknown> = {
      mode: "LIVE",
      cuts: { STRAT_A: { before: 0.08, after: 0.04 } },
    };
    if (level !== undefined) payload.level = level;
    setItems([row(30, REAPPLIED, "system", payload)]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe("Drawdown tier re-applied after a restart");
    expect(r.headline).not.toMatch(/ {2}/);
    expect(r.detail).toBe("1 strategy cut back to the tier's size");
  });

  it("control — with a level: 'Drawdown tier <level> re-applied after a restart'", () => {
    setItems([
      row(31, REAPPLIED, "system", {
        level: "DRAWDOWN_THROTTLE_25PCT",
        mode: "PAPER",
        cuts: { STRAT_A: { before: null, after: 0.02 }, STRAT_B: { before: 0.08, after: 0.02 } },
      }),
    ]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toBe("Drawdown tier DRAWDOWN_THROTTLE_25PCT re-applied after a restart");
    expect(r.detail).toBe("2 strategies cut back to the tier's size");
  });
});

const TARGET = "SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE";

describe("DecisionFeed — P.101 review 16 held reallocator cut", () => {
  it("the detail says one the reallocator stops sizing returns to its design sleeve at the next relaunch", () => {
    setItems([
      row(40, TARGET, "system", { strategy_id: "MOMENTUM_BREAKOUT", raw: "nan", applied_pct: 0.0 }),
    ]);
    render(<DecisionFeed />);
    const r = onlyRow();
    expect(r.headline).toMatch(
      /MOMENTUM_BREAKOUT held at 0% — its saved reallocator cut is not a usable number/,
    );
    expect(r.detail).toBe(
      "A weekly reallocation that sizes this strategy re-derives the cut; one that stops sizing it lets it return to its design sleeve at the next relaunch (a LIVE long-only exclusion keeps it at 0%). A drawdown-throttle recovery can also change it.",
    );
    expect(r.detail).not.toMatch(/until then it stays at 0%/);
  });
});
