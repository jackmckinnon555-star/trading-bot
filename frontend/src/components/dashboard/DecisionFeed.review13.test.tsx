/**
 * P.101 review 13 — the LIVE DECISIONS row for an incomplete kill
 * (KILL_SWITCH_INCOMPLETE) names an entry order that may still fill.
 *
 * The kill result carries `pending_entries_breaker_refused` (an entry the
 * broker's circuit breaker kept the kill from cancelling) and, new in round
 * 13, `pending_entries_rest_working` (the rest of a partly filled entry still
 * working). Before round 13 the row showed neither and always said "check
 * OPEN POSITIONS" — an order that could still fill lives under OPEN ORDERS.
 * Now each field adds its own bit, and either one makes the row say
 * "check OPEN ORDERS, OPEN POSITIONS". A row with neither (zeros included)
 * keeps the old wording (control).
 *
 * P.101 review 14 — updated pins: the app has no OPEN ORDERS panel, so the
 * detail now ends "— check OPEN POSITIONS and your broker (including its
 * open orders)" when an entry may still be live (round 13: "— check OPEN
 * ORDERS, OPEN POSITIONS and your broker"), and the breaker bit says what it
 * means for the operator: "an entry order may not have been cancelled
 * (broker breaker) and may still fill" (round 13: "an entry cancel was
 * refused by the broker breaker"). The rest bit is unchanged. The controls
 * also assert no open-orders wording in either spelling.
 *
 * P.101 review 18 — updated pin (the text above is kept as the history it
 * describes): the breaker and rest bits now follow their counts, as the kill
 * note does. `pending_entries_rest_working` 2 reads "parts of 2 entry orders
 * may still be working" (round 13-17: the fixed singular "part of an entry
 * order may still be working" whatever the count). The both-fields test sets
 * the rest count to 2, so it pins the counted plural; the breaker count stays
 * 1 (its singular bit, unchanged). The updated test fails on the pre-round-18
 * DecisionFeed.tsx and passes now; the others are unchanged.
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

const INCOMPLETE = "KILL_SWITCH_INCOMPLETE";
const REST = "part of an entry order may still be working";
// P.101 review 14 — was "an entry cancel was refused by the broker breaker".
const BREAKER =
  "an entry order may not have been cancelled (broker breaker) and may still fill";
// P.101 review 14 — was "— check OPEN ORDERS, OPEN POSITIONS and your broker".
const ENTRY_TAIL = "— check OPEN POSITIONS and your broker (including its open orders)";
const PLAIN_TAIL = "— check OPEN POSITIONS and your broker";

function killRow(payload: Record<string, unknown>): AuditItem {
  return { id: 1, ts: "2026-09-21T14:00:00", action: INCOMPLETE, user: "operator", payload };
}

/** The detail text of the one incomplete-kill row. */
function detail(): string {
  const li = screen.getByText(/Kill engaged — but NOT confirmed flat/).closest("li");
  expect(li).not.toBeNull();
  const text = li!.children[2]?.children[1]?.textContent;
  expect(text).toBeTruthy();
  return text!;
}

beforeEach(() => {
  try {
    localStorage.clear();
  } catch {
    /* ignore */
  }
  setItems([]);
});

describe("DecisionFeed — P.101 review 13 incomplete kill with a live entry", () => {
  // P.101 review 14 — updated: the tail points at the broker's open orders
  // (round 13: "check OPEN ORDERS, OPEN POSITIONS and your broker").
  it("a still-working entry rest adds its bit and says to check the broker's open orders", () => {
    setItems([killRow({ unverified: 1, pending_entries_rest_working: 1 })]);
    render(<DecisionFeed />);
    const d = detail();
    expect(d).toBe(`1 unconfirmed · ${REST} ${ENTRY_TAIL}`);
    expect(d).not.toMatch(/OPEN ORDERS/);
  });

  // P.101 review 14 — updated: the breaker bit says the entry may not have
  // been cancelled and may still fill (round 13: "an entry cancel was
  // refused by the broker breaker"), and the tail as above.
  it("an entry cancel refused by the breaker adds its bit and says to check the broker's open orders", () => {
    setItems([
      killRow({ unverified: 2, breaker_open: true, pending_entries_breaker_refused: 1 }),
    ]);
    render(<DecisionFeed />);
    const d = detail();
    expect(d).toBe(`2 unconfirmed · broker breaker open · ${BREAKER} ${ENTRY_TAIL}`);
    expect(d).not.toMatch(/OPEN ORDERS/);
    expect(d).not.toMatch(/cancel was refused/);
  });

  // P.101 review 14 — updated: both new bits, and the open-orders pointer
  // once, at the end of the tail.
  // P.101 review 18 — updated: the rest bit follows its count, so 2 still-
  // working rests read "parts of 2 entry orders may still be working" (round
  // 13-17: the singular "part of an entry order ..." for any count); the
  // breaker bit (count 1) keeps its singular; still breaker first, the
  // pointer once.
  it("both entry fields add both bits, breaker first, the rest bit counted, and the broker's open orders once", () => {
    setItems([
      killRow({
        unverified: 3,
        timeouts: 1,
        pending_entries_breaker_refused: 1,
        pending_entries_rest_working: 2,
      }),
    ]);
    render(<DecisionFeed />);
    const d = detail();
    expect(d).toBe(
      `3 unconfirmed · 1 timed out · ${BREAKER} · parts of 2 entry orders may still be working ${ENTRY_TAIL}`,
    );
    expect(d).not.toContain(REST);
    expect(d.match(/open orders/gi)).toHaveLength(1);
    expect(d).not.toMatch(/OPEN ORDERS/);
  });

  it("control — neither entry field set: no entry bit, check OPEN POSITIONS only", () => {
    setItems([killRow({ unverified: 2, timeouts: 1, not_attempted: 1, budget_expired: true })]);
    render(<DecisionFeed />);
    const d = detail();
    expect(d).toBe(`2 unconfirmed · 1 timed out · 1 not attempted · budget expired ${PLAIN_TAIL}`);
    // P.101 review 14 — no open-orders pointer in either spelling.
    expect(d).not.toMatch(/open orders/i);
    expect(d).not.toMatch(/entry/);
  });

  it("control — both entry fields present but 0: check OPEN POSITIONS only", () => {
    setItems([
      killRow({
        unverified: 1,
        pending_entries_breaker_refused: 0,
        pending_entries_rest_working: 0,
      }),
    ]);
    render(<DecisionFeed />);
    expect(detail()).toBe(`1 unconfirmed ${PLAIN_TAIL}`);
  });
});
