/**
 * P.101 review 19 — LIVE DECISIONS rows: the incomplete kill
 * (KILL_SWITCH_INCOMPLETE) says which still-working entries could not be
 * read, says when no close was sent because the saved close records could
 * not be read, no longer says a partly filled residual entry "was left
 * working", and decides the open-orders clause on the same counts the bits
 * use.
 *
 * - New bit (round 18 showed nothing for it), last in the list and with no
 *   open-orders clause: `closes_not_sent_guards_unread` 1 "no close sent for
 *   a trade (close records unreadable)", N "no close sent for N trades
 *   (close records unreadable)" — the kill held these rows back, it never
 *   sent them (not a close in flight).
 * - New bit right after the still-working bit: of the
 *   `pending_entries_rest_working` entries, those whose latest read failed
 *   (`pending_entries_rest_working_unread`, capped at the working count):
 *   one working entry "it could not be read (fills unknown)"; one of
 *   several "one of them could not be read (fills unknown)"; N "N of them
 *   could not be read (fills unknown)".
 * - `residual_entries_partially_filled`: "a partly filled entry order with no
 *   open trade may still be working" / "N partly filled entry orders with no
 *   open trade may still be working" (round 18: "was left working" / "were
 *   left working" — its cancel may not have ended it).
 * - The " (including its open orders)" clause follows the counted values
 *   (`cnt`), as the bits do: a breaker-refused or still-working field that
 *   is not a positive number ("0", "n/a") shows no bit and now adds no
 *   clause (round 18 tested the raw field, so a truthy "0" added the clause
 *   with no bit to explain it).
 *
 * Tests named "control" pass on the pre-round-19 DecisionFeed.tsx too; every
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

describe("DecisionFeed — P.101 review 19 incomplete kill: no close sent (close records unreadable)", () => {
  it.each([
    [1, "no close sent for a trade (close records unreadable)"],
    [2, "no close sent for 2 trades (close records unreadable)"],
    [4, "no close sent for 4 trades (close records unreadable)"],
  ])("%i trade(s) held back: the counted bit, no open-orders clause", (n, bit) => {
    const d = renderKill({ unverified: n, closes_not_sent_guards_unread: n });
    expect(d).toBe(`${n} unconfirmed · ${bit} ${TAIL}`);
    expect(d).not.toContain(ORDERS);
    expect(d).not.toMatch(/in flight/);
  });

  it("last, after the closed-elsewhere bit", () => {
    const d = renderKill({
      unverified: 3,
      timeouts: 1,
      closed_elsewhere_fills_unconfirmed: 1,
      closed_elsewhere_fills_unconfirmed_shares: 2,
      closes_not_sent_guards_unread: 1,
    });
    expect(d).toBe(
      [
        "3 unconfirmed",
        "1 timed out",
        "2 shares an entry filled beyond its trade may still be held (closed outside the kill)",
        "no close sent for a trade (close records unreadable)",
      ].join(" · ") + ` ${TAIL}`,
    );
  });

  it("control — the field at 0 (or absent): no bit", () => {
    const d = renderKill({ unverified: 1, timeouts: 1, closes_not_sent_guards_unread: 0 });
    expect(d).toBe(`1 unconfirmed · 1 timed out ${TAIL}`);
    expect(d).not.toMatch(/no close sent|close records unreadable/);
  });
});

describe("DecisionFeed — P.101 review 19 incomplete kill: still-working entries that could not be read", () => {
  it.each([
    ["one working entry, unread", 1, 1, "part of an entry order may still be working", "it could not be read (fills unknown)"],
    ["one of two, unread", 2, 1, "parts of 2 entry orders may still be working", "one of them could not be read (fills unknown)"],
    ["one of four, unread", 4, 1, "parts of 4 entry orders may still be working", "one of them could not be read (fills unknown)"],
    ["two of three, unread", 3, 2, "parts of 3 entry orders may still be working", "2 of them could not be read (fills unknown)"],
    ["all three, unread", 3, 3, "parts of 3 entry orders may still be working", "3 of them could not be read (fills unknown)"],
  ])("%s: the unread bit right after the working bit, with the clause", (_label, working, unread, workingBit, unreadBit) => {
    const d = renderKill({
      unverified: 1,
      pending_entries_rest_working: working,
      pending_entries_rest_working_unread: unread,
    });
    expect(d).toBe(`1 unconfirmed · ${workingBit} · ${unreadBit} ${TAIL}${ORDERS}`);
  });

  it.each([
    ["one working, three unread", 1, 3, "part of an entry order may still be working", "it could not be read (fills unknown)"],
    ["two working, five unread", 2, 5, "parts of 2 entry orders may still be working", "2 of them could not be read (fills unknown)"],
  ])("%s: the unread count is capped at the working count", (_label, working, unread, workingBit, unreadBit) => {
    const d = renderKill({
      unverified: 1,
      pending_entries_rest_working: working,
      pending_entries_rest_working_unread: unread,
    });
    expect(d).toBe(`1 unconfirmed · ${workingBit} · ${unreadBit} ${TAIL}${ORDERS}`);
  });

  it("before the uncancelled entry bit", () => {
    const d = renderKill({
      unverified: 2,
      pending_entries_breaker_refused: 1,
      pending_entries_rest_working: 2,
      pending_entries_rest_working_unread: 1,
      residual_entries_uncancelled: 1,
    });
    expect(d).toBe(
      [
        "2 unconfirmed",
        "an entry order may not have been cancelled (broker breaker) and may still fill",
        "parts of 2 entry orders may still be working",
        "one of them could not be read (fills unknown)",
        "an unfilled entry order was not confirmed cancelled and may still fill",
      ].join(" · ") + ` ${TAIL}${ORDERS}`,
    );
  });

  it("control — unread with no entry still working: no bit and no clause", () => {
    const d = renderKill({
      unverified: 1,
      pending_entries_rest_working: 0,
      pending_entries_rest_working_unread: 2,
    });
    expect(d).toBe(`1 unconfirmed ${TAIL}`);
    expect(d).not.toMatch(/could not be read/);
  });

  it("control — working entries all read: the working bit alone", () => {
    const d = renderKill({
      unverified: 1,
      pending_entries_rest_working: 2,
      pending_entries_rest_working_unread: 0,
    });
    expect(d).toBe(`1 unconfirmed · parts of 2 entry orders may still be working ${TAIL}${ORDERS}`);
  });
});

describe("DecisionFeed — P.101 review 19 incomplete kill: a partly filled residual entry may still be working", () => {
  it.each([
    [1, "a partly filled entry order with no open trade may still be working"],
    [2, "2 partly filled entry orders with no open trade may still be working"],
    [3, "3 partly filled entry orders with no open trade may still be working"],
  ])("%i: 'may still be working', with the clause", (n, bit) => {
    const d = renderKill({ unverified: n, residual_entries_partially_filled: n });
    expect(d).toBe(`${n} unconfirmed · ${bit} ${TAIL}${ORDERS}`);
    expect(d).not.toMatch(/left working/);
  });
});

describe("DecisionFeed — P.101 review 19 incomplete kill: the open-orders clause follows the counts", () => {
  it.each([
    ["breaker-refused '0'", { pending_entries_breaker_refused: "0" }],
    ["still-working '0'", { pending_entries_rest_working: "0" }],
    ["still-working 'n/a'", { pending_entries_rest_working: "n/a" }],
    ["both '0'", { pending_entries_breaker_refused: "0", pending_entries_rest_working: "0" }],
  ])("%s: no bit, so no clause", (_label, fields) => {
    const d = renderKill({ unverified: 1, ...fields });
    expect(d).toBe(`1 unconfirmed ${TAIL}`);
    expect(d).not.toContain(ORDERS);
  });

  it("control — numeric 0 for both: no bit, no clause", () => {
    const d = renderKill({
      unverified: 1,
      pending_entries_breaker_refused: 0,
      pending_entries_rest_working: 0,
    });
    expect(d).toBe(`1 unconfirmed ${TAIL}`);
  });

  it("control — a counted breaker-refused entry keeps the clause", () => {
    const d = renderKill({ unverified: 1, pending_entries_breaker_refused: 1 });
    expect(d).toBe(
      `1 unconfirmed · an entry order may not have been cancelled (broker breaker) and may still fill ${TAIL}${ORDERS}`,
    );
  });
});

describe("DecisionFeed — P.101 review 19 incomplete kill: the bit order", () => {
  it("every bit at once, counted, in order, the open-orders clause once", () => {
    const d = renderKill({
      unverified: 25,
      timeouts: 1,
      not_attempted: 1,
      budget_expired: true,
      breaker_open: true,
      pending_entries_breaker_refused: 2,
      pending_entries_rest_working: 3,
      pending_entries_rest_working_unread: 2,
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
        "2 of them could not be read (fills unknown)",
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
  });

  it("the singular bits in the same order", () => {
    const d = renderKill({
      unverified: 5,
      pending_entries_rest_working: 1,
      pending_entries_rest_working_unread: 1,
      residual_entries_partially_filled: 1,
      closes_not_sent_guards_unread: 1,
    });
    expect(d).toBe(
      [
        "5 unconfirmed",
        "part of an entry order may still be working",
        "it could not be read (fills unknown)",
        "a partly filled entry order with no open trade may still be working",
        "no close sent for a trade (close records unreadable)",
      ].join(" · ") + ` ${TAIL}${ORDERS}`,
    );
  });
});
