/**
 * P.101 review 18 — LIVE DECISIONS rows: the incomplete kill
 * (KILL_SWITCH_INCOMPLETE) counts the breaker-refused and still-working entry
 * bits, words an entry of no open trade that was neither confirmed cancelled
 * nor read, and shows shares an entry filled beyond a trade that was closed
 * outside the kill.
 *
 * - Counted bits (round 17 showed one fixed singular string whatever the
 *   count):
 *   `pending_entries_breaker_refused` N: "N entry orders may not have been
 *   cancelled (broker breaker) and may still fill";
 *   `pending_entries_rest_working` N: "parts of N entry orders may still be
 *   working". Their singular forms are unchanged (controls). Both keep the
 *   " (including its open orders)" clause.
 * - `residual_entries_unread` (the kill also counts one whose cancel failed,
 *   timed out or was never sent): 1 "an entry order with no open trade was
 *   not confirmed cancelled or read (may have filled)", N "N entry orders
 *   with no open trade were not confirmed cancelled or read (may have
 *   filled)". Round 17: "... could not be read (may have filled)".
 * - New bit (round 17 showed nothing for it): shares an entry filled beyond
 *   what its trade recorded, where the trade was closed outside the kill
 *   (`closed_elsewhere_fills_unconfirmed_shares` /
 *   `closed_elsewhere_fills_unconfirmed`): "N share(s) an entry filled beyond
 *   its trade may still be held (closed outside the kill)", "N shares R
 *   entries filled beyond their trades may still be held (closed outside the
 *   kill)"; with no share count "an entry filled beyond its trade; may still
 *   be held (closed outside the kill)" / "entries filled beyond their trades;
 *   may still be held (closed outside the kill)". It comes last, after the
 *   rest-filled bit, and adds no open-orders clause.
 *
 * Tests named "control" pass on the pre-round-18 DecisionFeed.tsx too; every
 * other test fails there and passes now.
 *
 * P.101 review 19 — updated pin (the text above is kept as the history it
 * describes; the updated test fails on the pre-round-19 DecisionFeed.tsx and
 * passes now):
 * - the every-bit test: `residual_entries_partially_filled` 2 reads "2 partly
 *   filled entry orders with no open trade may still be working" (round
 *   16-18: "were left working"; the kill now cancels such an entry after its
 *   closes and counts one whose cancel did not end it, or that last read
 *   working before a read failed). It also sets round 19's fields:
 *   `pending_entries_rest_working_unread` 1 (of the 3 entries whose rest may
 *   still be working, the one whose latest read failed), "one of them could
 *   not be read (fills unknown)", right after the rest-working bit; and
 *   `closes_not_sent_guards_unread` 2 (trades the kill sent no close for
 *   because the saved record of closes already sent could not be read), "no
 *   close sent for 2 trades (close records unreadable)", last, after the
 *   elsewhere bit. The open-orders clause still appears once.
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

describe("DecisionFeed — P.101 review 18 incomplete kill: breaker-refused and still-working entries, counted", () => {
  it("control — one entry the breaker kept from being cancelled: the singular bit, with the open-orders clause", () => {
    const d = renderKill({ unverified: 1, pending_entries_breaker_refused: 1 });
    expect(d).toBe(
      `1 unconfirmed · an entry order may not have been cancelled (broker breaker) and may still fill ${TAIL}${ORDERS}`,
    );
  });

  it.each([
    [2, "2 entry orders may not have been cancelled (broker breaker) and may still fill"],
    [3, "3 entry orders may not have been cancelled (broker breaker) and may still fill"],
  ])("%i entries the breaker kept from being cancelled: the counted plural, with the clause", (n, bit) => {
    const d = renderKill({ unverified: n, pending_entries_breaker_refused: n });
    expect(d).toBe(`${n} unconfirmed · ${bit} ${TAIL}${ORDERS}`);
    expect(d).not.toMatch(/an entry order may not have been cancelled/);
  });

  it("control — part of one entry still working: the singular bit, with the open-orders clause", () => {
    const d = renderKill({ unverified: 1, pending_entries_rest_working: 1 });
    expect(d).toBe(`1 unconfirmed · part of an entry order may still be working ${TAIL}${ORDERS}`);
  });

  it.each([
    [2, "parts of 2 entry orders may still be working"],
    [4, "parts of 4 entry orders may still be working"],
  ])("parts of %i entries still working: the counted plural, with the clause", (n, bit) => {
    const d = renderKill({ unverified: n, pending_entries_rest_working: n });
    expect(d).toBe(`${n} unconfirmed · ${bit} ${TAIL}${ORDERS}`);
    expect(d).not.toMatch(/part of an entry order/);
  });
});

describe("DecisionFeed — P.101 review 18 incomplete kill: an entry of no open trade neither confirmed cancelled nor read", () => {
  it.each([
    [1, "an entry order with no open trade was not confirmed cancelled or read (may have filled)"],
    [2, "2 entry orders with no open trade were not confirmed cancelled or read (may have filled)"],
    [3, "3 entry orders with no open trade were not confirmed cancelled or read (may have filled)"],
  ])("%i: the new wording, with the open-orders clause", (n, bit) => {
    const d = renderKill({ unverified: n, residual_entries_unread: n });
    expect(d).toBe(`${n} unconfirmed · ${bit} ${TAIL}${ORDERS}`);
    expect(d).not.toMatch(/could not be read \(may have filled\)/);
  });
});

describe("DecisionFeed — P.101 review 18 incomplete kill: shares beyond a trade closed outside the kill", () => {
  it.each([
    ["1 share, one entry", 1, 1, "1 share an entry filled beyond its trade may still be held (closed outside the kill)"],
    ["4 shares, one entry", 4, 1, "4 shares an entry filled beyond its trade may still be held (closed outside the kill)"],
    ["3 shares, two entries", 3, 2, "3 shares 2 entries filled beyond their trades may still be held (closed outside the kill)"],
    ["9 shares, three entries", 9, 3, "9 shares 3 entries filled beyond their trades may still be held (closed outside the kill)"],
  ])("%s: the counted form, no open-orders clause", (_label, shares, rows, bit) => {
    const d = renderKill({
      unverified: rows,
      closed_elsewhere_fills_unconfirmed: rows,
      closed_elsewhere_fills_unconfirmed_shares: shares,
    });
    expect(d).toBe(`${rows} unconfirmed · ${bit} ${TAIL}`);
    expect(d).not.toContain(ORDERS);
    expect(d).not.toMatch(/not closed/);
  });

  it.each([
    ["one entry", 1, "an entry filled beyond its trade; may still be held (closed outside the kill)"],
    ["two entries", 2, "entries filled beyond their trades; may still be held (closed outside the kill)"],
  ])("no share count, %s: the generic form, no open-orders clause", (_label, rows, bit) => {
    const d = renderKill({ unverified: rows, closed_elsewhere_fills_unconfirmed: rows });
    expect(d).toBe(`${rows} unconfirmed · ${bit} ${TAIL}`);
    expect(d).not.toContain(ORDERS);
  });

  it("after the rest-filled bit: shares not closed, then shares that may still be held", () => {
    const d = renderKill({
      unverified: 2,
      pending_entries_rest_filled: 1,
      pending_entries_rest_filled_shares: 2,
      closed_elsewhere_fills_unconfirmed: 1,
      closed_elsewhere_fills_unconfirmed_shares: 1,
    });
    expect(d).toBe(
      [
        "2 unconfirmed",
        "2 shares an entry filled beyond what was closed for its trade were not closed",
        "1 share an entry filled beyond its trade may still be held (closed outside the kill)",
      ].join(" · ") + ` ${TAIL}`,
    );
  });

  it("control — the closed-elsewhere fields at 0: no bit", () => {
    const d = renderKill({
      unverified: 1,
      timeouts: 1,
      closed_elsewhere_fills_unconfirmed: 0,
      closed_elsewhere_fills_unconfirmed_shares: 0,
    });
    expect(d).toBe(`1 unconfirmed · 1 timed out ${TAIL}`);
    expect(d).not.toMatch(/may still be held|closed outside the kill/);
  });
});

describe("DecisionFeed — P.101 review 18 incomplete kill: the bit order", () => {
  // P.101 review 19 — updated: the partial bit says "may still be working"
  // (round 17/18: "were left working"), and round 19's fields are set too:
  // pending_entries_rest_working_unread 1 (of the 3 working entries), "one of
  // them could not be read (fills unknown)", right after the rest-working
  // bit; closes_not_sent_guards_unread 2, "no close sent for 2 trades (close
  // records unreadable)", last. The clause still once.
  it("every bit at once, counted, in order, the open-orders clause once", () => {
    const d = renderKill({
      unverified: 25,
      timeouts: 1,
      not_attempted: 1,
      budget_expired: true,
      breaker_open: true,
      pending_entries_breaker_refused: 2,
      pending_entries_rest_working: 3,
      pending_entries_rest_working_unread: 1,
      residual_entries_uncancelled: 2,
      pending_entries_unfilled_uncancelled: 2,
      residual_entries_partially_filled: 2,
      residual_entries_filled_unowned: 2,
      residual_entries_unread: 2,
      entry_fills_unread: 2,
      open_orders_unread: 1,
      pending_entries_rest_filled: 2,
      pending_entries_rest_filled_shares: 5,
      closed_elsewhere_fills_unconfirmed: 2,
      closed_elsewhere_fills_unconfirmed_shares: 3,
      closes_not_sent_guards_unread: 2,
    });
    expect(d).toBe(
      [
        "25 unconfirmed",
        "1 timed out",
        "1 not attempted",
        "budget expired",
        "broker breaker open",
        "2 entry orders may not have been cancelled (broker breaker) and may still fill",
        "parts of 3 entry orders may still be working",
        "one of them could not be read (fills unknown)",
        "2 unfilled entry orders were not confirmed cancelled and may still fill",
        "2 unfilled entry orders of open trades were not confirmed cancelled",
        "2 partly filled entry orders with no open trade may still be working",
        "2 entry orders filled with no open trade (not closed by the kill)",
        "2 entry orders with no open trade were not confirmed cancelled or read (may have filled)",
        "the entry orders of 2 closed trades could not be read",
        "the open-order list could not be read",
        "5 shares 2 entries filled beyond what was closed for their trades were not closed",
        "3 shares 2 entries filled beyond their trades may still be held (closed outside the kill)",
        "no close sent for 2 trades (close records unreadable)",
      ].join(" · ") + ` ${TAIL}${ORDERS}`,
    );
    expect(d.split(ORDERS)).toHaveLength(2);
    expect(d).not.toMatch(/left working/);
  });

  it("the singular bits in the same order, before the uncancelled entry, the elsewhere bit last", () => {
    const d = renderKill({
      unverified: 5,
      pending_entries_breaker_refused: 1,
      pending_entries_rest_working: 1,
      residual_entries_uncancelled: 1,
      residual_entries_unread: 1,
      closed_elsewhere_fills_unconfirmed: 1,
    });
    expect(d).toBe(
      [
        "5 unconfirmed",
        "an entry order may not have been cancelled (broker breaker) and may still fill",
        "part of an entry order may still be working",
        "an unfilled entry order was not confirmed cancelled and may still fill",
        "an entry order with no open trade was not confirmed cancelled or read (may have filled)",
        "an entry filled beyond its trade; may still be held (closed outside the kill)",
      ].join(" · ") + ` ${TAIL}${ORDERS}`,
    );
  });
});
