/**
 * P.101 review 17 — LIVE DECISIONS rows: the incomplete kill
 * (KILL_SWITCH_INCOMPLETE) names each entry-order bit with its count, as the
 * kill note does (R16-CLAIM-8), and shows the reads the kill could not make.
 *
 * - Counted bits (round 16 used one fixed singular string whatever the
 *   count):
 *   `residual_entries_uncancelled` 1: "an unfilled entry order was not
 *   confirmed cancelled and may still fill", N: "N unfilled entry orders were
 *   not confirmed cancelled and may still fill" (round 16: "an unfilled entry
 *   order could not be cancelled and may still fill" — an accepted cancel can
 *   leave the order working);
 *   `residual_entries_partially_filled` N: "N partly filled entry orders with
 *   no open trade were left working";
 *   `residual_entries_filled_unowned` N: "N entry orders filled with no open
 *   trade (not closed by the kill)". Their singular forms are unchanged
 *   (controls).
 * - New bits (round 16 showed nothing for them):
 *   `pending_entries_unfilled_uncancelled` (an open trade's unfilled entry
 *   still working): "an unfilled entry order of an open trade was not
 *   confirmed cancelled" / "N unfilled entry orders of open trades were not
 *   confirmed cancelled", with the " (including its open orders)" clause;
 *   `residual_entries_unread` (an entry order of no open trade the kill could
 *   not read after its cancel): "an entry order with no open trade could not
 *   be read (may have filled)" / "N entry orders with no open trade could not
 *   be read (may have filled)", with the clause;
 *   `entry_fills_unread` (a closed trade's entry the kill could not read):
 *   "the entry order of a closed trade could not be read" / "the entry orders
 *   of N closed trades could not be read", with no clause (nothing of it is
 *   known to be working).
 * - Shares an entry filled beyond what was closed for its trade (its legs or
 *   another path may have closed it, not the kill): "N share(s) an entry
 *   filled beyond what was closed for its trade was/were not closed", "N
 *   shares R entries filled beyond what was closed for their trades were not
 *   closed"; generic "an entry filled beyond what was closed for its trade;
 *   not closed" / "entries filled beyond what was closed for their trades;
 *   not closed". Round 16: "beyond the kill's close(s)".
 *
 * Tests named "control" pass on the pre-round-17 DecisionFeed.tsx too; every
 * other test fails there and passes now.
 *
 * P.101 review 18 — updated pins (the text above is kept as the history it
 * describes; each updated test fails on the pre-round-18 DecisionFeed.tsx and
 * passes now):
 * - `residual_entries_unread` now also counts an entry order of no open trade
 *   whose cancel failed, timed out or was never sent (the kill reads every
 *   residual order after the cancels), so its bit reads "an entry order with
 *   no open trade was not confirmed cancelled or read (may have filled)" / "N
 *   entry orders with no open trade were not confirmed cancelled or read (may
 *   have filled)", still with the clause. Round 17: "... could not be read
 *   (may have filled)".
 * - the every-bit test also sets the fields round 18 counts or adds:
 *   `pending_entries_breaker_refused` 2 ("2 entry orders may not have been
 *   cancelled (broker breaker) and may still fill") and
 *   `pending_entries_rest_working` 3 ("parts of 3 entry orders may still be
 *   working"), first, in that order (round 17: fixed singular strings, so the
 *   test left them out); and `closed_elsewhere_fills_unconfirmed` 2 with 4
 *   shares ("4 shares 2 entries filled beyond their trades may still be held
 *   (closed outside the kill)"), last, after the filled shares. The clause
 *   still appears once.
 *
 * P.101 review 19 — updated pins (the text above is kept as the history it
 * describes; each updated test fails on the pre-round-19 DecisionFeed.tsx and
 * passes now):
 * - `residual_entries_partially_filled` 1: "a partly filled entry order with
 *   no open trade may still be working", N: "N partly filled entry orders
 *   with no open trade may still be working" (round 16-18: "was left
 *   working" / "were left working"). The kill now cancels such an entry after
 *   its closes and counts one whose cancel did not end it, or that last read
 *   working before a read failed, so "left working" no longer describes it.
 *   Still the open-orders clause. The singular test was a control (its text
 *   was unchanged in round 17); it now fails on the pre-round-19 code too, so
 *   it is no longer named "control".
 * - the every-bit test also sets round 19's entry field
 *   `pending_entries_rest_working_unread` 2 (of the 3 entries whose rest may
 *   still be working, those whose latest read failed): "2 of them could not
 *   be read (fills unknown)", right after the rest-working bit. The clause
 *   still appears once.
 * - the all-zero control also sets round 19's fields
 *   (`pending_entries_rest_working_unread`, `closes_not_sent_guards_unread`)
 *   at 0; it still passes on both.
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

describe("DecisionFeed — P.101 review 17 incomplete kill: counted entry-order bits", () => {
  it("one uncancelled entry: 'was not confirmed cancelled', with the open-orders clause", () => {
    const d = renderKill({ unverified: 1, residual_entries_uncancelled: 1 });
    expect(d).toBe(
      `1 unconfirmed · an unfilled entry order was not confirmed cancelled and may still fill ${TAIL}${ORDERS}`,
    );
    expect(d).not.toMatch(/could not be cancelled/);
  });

  it.each([
    [2, "2 unfilled entry orders were not confirmed cancelled and may still fill"],
    [3, "3 unfilled entry orders were not confirmed cancelled and may still fill"],
  ])("%i uncancelled entries: the counted plural, with the open-orders clause", (n, bit) => {
    const d = renderKill({ unverified: n, residual_entries_uncancelled: n });
    expect(d).toBe(`${n} unconfirmed · ${bit} ${TAIL}${ORDERS}`);
  });

  // P.101 review 19 — updated, no longer a control: "may still be working"
  // (round 16-18: "was left working"); its cancel may not have ended it.
  // Still the singular bit and the clause.
  it("one partly filled entry of no open trade: the singular bit ('may still be working') and the clause", () => {
    const d = renderKill({ unverified: 1, residual_entries_partially_filled: 1 });
    expect(d).toBe(
      `1 unconfirmed · a partly filled entry order with no open trade may still be working ${TAIL}${ORDERS}`,
    );
    expect(d).not.toMatch(/left working/);
  });

  // P.101 review 19 — updated: "may still be working" (round 17/18: "were
  // left working"); still counted, with the clause.
  it.each([
    [2, "2 partly filled entry orders with no open trade may still be working"],
    [3, "3 partly filled entry orders with no open trade may still be working"],
  ])("%i partly filled entries of no open trade: the counted plural, with the clause", (n, bit) => {
    const d = renderKill({ unverified: n, residual_entries_partially_filled: n });
    expect(d).toBe(`${n} unconfirmed · ${bit} ${TAIL}${ORDERS}`);
    expect(d).not.toMatch(/left working/);
  });

  it("control — one entry filled with no open trade: the singular bit, no clause", () => {
    const d = renderKill({ unverified: 1, residual_entries_filled_unowned: 1 });
    expect(d).toBe(
      `1 unconfirmed · an entry order filled with no open trade (not closed by the kill) ${TAIL}`,
    );
  });

  it.each([
    [2, "2 entry orders filled with no open trade (not closed by the kill)"],
    [4, "4 entry orders filled with no open trade (not closed by the kill)"],
  ])("%i entries filled with no open trade: the counted plural, no clause", (n, bit) => {
    const d = renderKill({ unverified: n, residual_entries_filled_unowned: n });
    expect(d).toBe(`${n} unconfirmed · ${bit} ${TAIL}`);
    expect(d).not.toContain(ORDERS);
  });
});

describe("DecisionFeed — P.101 review 17 incomplete kill: the new bits", () => {
  it.each([
    [1, "an unfilled entry order of an open trade was not confirmed cancelled"],
    [2, "2 unfilled entry orders of open trades were not confirmed cancelled"],
  ])(
    "an open trade's unfilled entry still working (%i): its bit and, alone, the open-orders clause",
    (n, bit) => {
      const d = renderKill({ unverified: n, pending_entries_unfilled_uncancelled: n });
      expect(d).toBe(`${n} unconfirmed · ${bit} ${TAIL}${ORDERS}`);
    },
  );

  // P.101 review 18 — updated: "was/were not confirmed cancelled or read"
  // (round 17: "could not be read"); the count now also takes an entry of no
  // open trade whose cancel failed, timed out or was never sent. Still the
  // open-orders clause alone.
  it.each([
    [1, "an entry order with no open trade was not confirmed cancelled or read (may have filled)"],
    [3, "3 entry orders with no open trade were not confirmed cancelled or read (may have filled)"],
  ])(
    "an entry of no open trade not confirmed cancelled or read (%i): its bit and, alone, the open-orders clause",
    (n, bit) => {
      const d = renderKill({ unverified: n, residual_entries_unread: n });
      expect(d).toBe(`${n} unconfirmed · ${bit} ${TAIL}${ORDERS}`);
      expect(d).not.toMatch(/could not be read/);
    },
  );

  it.each([
    [1, "the entry order of a closed trade could not be read"],
    [2, "the entry orders of 2 closed trades could not be read"],
  ])("a closed trade's entry the kill could not read (%i): its bit, no clause", (n, bit) => {
    const d = renderKill({ unverified: n, entry_fills_unread: n });
    expect(d).toBe(`${n} unconfirmed · ${bit} ${TAIL}`);
    expect(d).not.toContain(ORDERS);
  });

  // P.101 review 18 — updated: the residual-unread bit says "were not
  // confirmed cancelled or read" (round 17: "could not be read"), and the
  // bits round 18 counts or adds are set too: the breaker and rest-working
  // bits counted, first ("2 entry orders may not have been cancelled ...",
  // "parts of 3 entry orders may still be working"; round 17 had only fixed
  // singulars for them), and the shares past trades closed outside the kill,
  // last ("4 shares 2 entries filled beyond their trades may still be held
  // (closed outside the kill)"). The clause still once.
  // P.101 review 19 — updated: the partial bit says "may still be working"
  // (round 17/18: "were left working"), and round 19's entry field is set
  // too: pending_entries_rest_working_unread 2 (of the 3 working entries),
  // "2 of them could not be read (fills unknown)", right after the
  // rest-working bit. The clause still once.
  it("every entry-order bit at once, counted, in order, the open-orders clause once", () => {
    const d = renderKill({
      unverified: 25,
      pending_entries_breaker_refused: 2,
      pending_entries_rest_working: 3,
      pending_entries_rest_working_unread: 2,
      residual_entries_uncancelled: 2,
      pending_entries_unfilled_uncancelled: 3,
      residual_entries_partially_filled: 2,
      residual_entries_filled_unowned: 2,
      residual_entries_unread: 2,
      entry_fills_unread: 3,
      open_orders_unread: 1,
      pending_entries_rest_filled: 2,
      pending_entries_rest_filled_shares: 7,
      closed_elsewhere_fills_unconfirmed: 2,
      closed_elsewhere_fills_unconfirmed_shares: 4,
    });
    expect(d).toBe(
      [
        "25 unconfirmed",
        "2 entry orders may not have been cancelled (broker breaker) and may still fill",
        "parts of 3 entry orders may still be working",
        "2 of them could not be read (fills unknown)",
        "2 unfilled entry orders were not confirmed cancelled and may still fill",
        "3 unfilled entry orders of open trades were not confirmed cancelled",
        "2 partly filled entry orders with no open trade may still be working",
        "2 entry orders filled with no open trade (not closed by the kill)",
        "2 entry orders with no open trade were not confirmed cancelled or read (may have filled)",
        "the entry orders of 3 closed trades could not be read",
        "the open-order list could not be read",
        "7 shares 2 entries filled beyond what was closed for their trades were not closed",
        "4 shares 2 entries filled beyond their trades may still be held (closed outside the kill)",
      ].join(" · ") + ` ${TAIL}${ORDERS}`,
    );
    expect(d.split(ORDERS)).toHaveLength(2);
    expect(d).not.toMatch(/left working/);
  });

  // P.101 review 19 — control, extended: round 19's fields at 0 too.
  it("control — every entry field at 0 (the new ones included): no entry bit, no open-orders clause", () => {
    const d = renderKill({
      unverified: 2,
      timeouts: 1,
      not_attempted: 1,
      budget_expired: true,
      pending_entries_breaker_refused: 0,
      pending_entries_rest_working: 0,
      pending_entries_rest_working_unread: 0,
      closes_not_sent_guards_unread: 0,
      residual_entries_uncancelled: 0,
      pending_entries_unfilled_uncancelled: 0,
      residual_entries_partially_filled: 0,
      residual_entries_filled_unowned: 0,
      residual_entries_unread: 0,
      entry_fills_unread: 0,
      open_orders_unread: 0,
      pending_entries_rest_filled: 0,
      pending_entries_rest_filled_shares: 0,
    });
    expect(d).toBe(`2 unconfirmed · 1 timed out · 1 not attempted · budget expired ${TAIL}`);
    expect(d).not.toMatch(/entry|open orders|open-order/);
    expect(d).not.toMatch(/could not be read|no close sent/);
  });
});

describe("DecisionFeed — P.101 review 17 incomplete kill: shares beyond what was closed for the trade", () => {
  it.each([
    ["1 share, one entry", 1, 1, "1 share an entry filled beyond what was closed for its trade was not closed"],
    ["3 shares, one entry", 3, 1, "3 shares an entry filled beyond what was closed for its trade were not closed"],
    ["5 shares, two entries", 5, 2, "5 shares 2 entries filled beyond what was closed for their trades were not closed"],
    ["7 shares, three entries", 7, 3, "7 shares 3 entries filled beyond what was closed for their trades were not closed"],
  ])("%s: the counted form names what was closed for the trade(s)", (_label, shares, rows, bit) => {
    const d = renderKill({
      unverified: rows,
      pending_entries_rest_filled: rows,
      pending_entries_rest_filled_shares: shares,
    });
    expect(d).toBe(`${rows} unconfirmed · ${bit} ${TAIL}`);
    expect(d).not.toMatch(/the kill's close/);
    expect(d).not.toContain(ORDERS);
  });

  it.each([
    ["one entry", 1, "an entry filled beyond what was closed for its trade; not closed"],
    ["two entries", 2, "entries filled beyond what was closed for their trades; not closed"],
  ])("no share count, %s: the generic form", (_label, rows, bit) => {
    const d = renderKill({ unverified: rows, pending_entries_rest_filled: rows });
    expect(d).toBe(`${rows} unconfirmed · ${bit} ${TAIL}`);
    expect(d).not.toMatch(/the kill's close/);
  });
});
