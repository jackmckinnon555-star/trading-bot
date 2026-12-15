/**
 * P.101 review 14 — LIVE DECISIONS rows: the incomplete kill
 * (KILL_SWITCH_INCOMPLETE) and the two sleeve holds.
 *
 * Incomplete kill:
 * - `pending_entries_rest_filled_shares` (new) adds "N share(s) an entry
 *   bought after the kill settled it was/were not closed"; with only
 *   `pending_entries_rest_filled` set, a generic form. The kill does not sell
 *   such shares, so the row must say so.
 * - `residual_entries_partially_filled` (new: a partly filled entry order of
 *   this install that belongs to no open trade) adds the same "part of an
 *   entry order may still be working" bit as `pending_entries_rest_working`.
 * - the breaker bit now reads "an entry order may not have been cancelled
 *   (broker breaker) and may still fill" (round 13: "an entry cancel was
 *   refused by the broker breaker").
 * - the app has no OPEN ORDERS panel: the detail always ends "— check OPEN
 *   POSITIONS and your broker", plus " (including its open orders)" when an
 *   entry order may still be live. Round 13 said "check OPEN ORDERS, OPEN
 *   POSITIONS and your broker". Shares an entry already bought are
 *   positions, not a live order, so they alone add no open-orders clause.
 *
 * Sleeve holds: the held-lock row now says an unlock also ends the hold; the
 * held-cut row says the next weekly reallocation re-derives the cut only when
 * it sizes the strategy, else it stays at 0% until the next relaunch.
 *
 * Tests named "control" pass on the pre-round-14 DecisionFeed.tsx too; every
 * other test fails there and passes now.
 *
 * P.101 review 15 — updated pins (the text above is kept as the history it
 * describes):
 * - the rest-filled bit says "filled", not "bought" (a short entry sells),
 *   and names the entries in the plural when more than one did
 *   (`pending_entries_rest_filled` > 1): "N share(s) an entry filled after
 *   the kill settled it was/were not closed", "N shares entries filled after
 *   the kill settled them were not closed"; generic "an entry filled more
 *   after the kill settled it; not closed" / "entries filled more after the
 *   kill settled them; not closed". Round 14 said "bought", always singular.
 * - `residual_entries_partially_filled` was REMOVED in round 15 (the backend
 *   no longer counts or sends it), so it adds no bit and no open-orders
 *   clause; round 14's test that it added the rest bit is replaced by one
 *   that pins its absence (the removed bit is not re-pinned as intended).
 * - `residual_entries_uncancelled` (new: an unfilled entry order of this
 *   install the kill could not cancel) adds "an unfilled entry order could
 *   not be cancelled and may still fill" and the open-orders clause; the
 *   every-field test sets it in the removed field's place.
 * - sleeve holds: the held-lock row names the Strategy Lab slider only (the
 *   app has no unlock control; round 14 added "an unlock also ends it"); the
 *   held-cut row says a weekly reallocation that sizes the strategy
 *   re-derives the cut and it stays at 0% until then (round 14: "the next
 *   weekly reallocation ... if it does not, ... until the next relaunch").
 *
 * P.101 review 16 — updated pins (the text above is kept as the history it
 * describes):
 * - the rest-filled shares are now measured against the close the kill sent
 *   for the trade, after all its closes: "N share(s) an entry filled beyond
 *   the kill's close was/were not closed", with the entry count named when
 *   more than one ("N shares R entries filled beyond the kill's closes were
 *   not closed"); generic "an entry filled beyond the kill's close; not
 *   closed" / "entries filled beyond the kill's closes; not closed". Round
 *   15 said "filled after the kill settled it/them" ("filled more after" in
 *   the generic form), which no longer describes what is counted.
 * - `residual_entries_partially_filled` is BACK (round 16 counts a partly
 *   filled entry order of this install that no open trade owns and that is
 *   not an entry of a row the kill handled): it adds its own bit, "a partly
 *   filled entry order with no open trade was left working" (not the rest
 *   bit), and the open-orders clause. Round 15's pin of its absence is
 *   replaced by one of the round-16 row.
 * - the every-field test also sets round 16's residual fields
 *   (`residual_entries_partially_filled`, `residual_entries_filled_unowned`,
 *   `open_orders_unread`) and pins their order; the clause still appears
 *   once.
 * - sleeve holds: the held-cut row says a reallocation that stops sizing the
 *   strategy lets it return to its design sleeve at the next relaunch (a
 *   LIVE long-only exclusion keeps it at 0%); round 15's "until then it
 *   stays at 0%" is gone.
 *
 * P.101 review 17 — updated pins (the text above is kept as the history it
 * describes; each updated test fails on the pre-round-17 DecisionFeed.tsx
 * and passes now):
 * - the rest-filled shares are measured against what was closed for the
 *   trade (its own legs or another path may have closed it, not the kill):
 *   "N share(s) an entry filled beyond what was closed for its trade
 *   was/were not closed", "N shares R entries filled beyond what was closed
 *   for their trades were not closed"; generic "an entry filled beyond what
 *   was closed for its trade; not closed" / "entries filled beyond what was
 *   closed for their trades; not closed". Round 16 said "beyond the kill's
 *   close(s)".
 * - `residual_entries_uncancelled`: "an unfilled entry order was not
 *   confirmed cancelled and may still fill" (a cancel the broker accepted can
 *   leave it working). Round 15/16 said "could not be cancelled".
 * - the every-field test also sets round 17's fields
 *   (`pending_entries_unfilled_uncancelled`, `residual_entries_unread`,
 *   `entry_fills_unread`) and pins their places; the open-orders clause still
 *   appears once.
 *
 * P.101 review 18 — updated pins (the text above is kept as the history it
 * describes; the updated test fails on the pre-round-18 DecisionFeed.tsx and
 * passes now):
 * - `residual_entries_unread` now also counts an entry order of no open trade
 *   whose cancel failed, timed out or was never sent (the kill reads it after
 *   the cancels), so its bit reads "an entry order with no open trade was not
 *   confirmed cancelled or read (may have filled)". Round 17: "... could not
 *   be read (may have filled)".
 * - the every-field test also sets round 18's fields
 *   (`closed_elsewhere_fills_unconfirmed`,
 *   `closed_elsewhere_fills_unconfirmed_shares`: shares an entry filled
 *   beyond a trade that was closed outside the kill) and pins their bit,
 *   "N shares an entry filled beyond its trade may still be held (closed
 *   outside the kill)", last, after the filled-shares bit. It adds no
 *   open-orders clause (shares, not a live order); the clause still appears
 *   once.
 *
 * P.101 review 19 — updated pins (the text above is kept as the history it
 * describes; each updated test fails on the pre-round-19 DecisionFeed.tsx and
 * passes now):
 * - `residual_entries_partially_filled`: "a partly filled entry order with no
 *   open trade may still be working" (round 16-18: "... was left working").
 *   The kill now cancels such an entry after its closes and counts one whose
 *   cancel did not end it, or that last read working before a read failed,
 *   so "left working" no longer describes it. Still its own bit (not the
 *   rest bit) and the open-orders clause.
 * - the every-field test also sets round 19's entry field
 *   `pending_entries_rest_working_unread` (of the entries whose rest may
 *   still be working, those whose latest read failed): with one working
 *   entry its bit, "it could not be read (fills unknown)", comes right after
 *   the rest bit. The clause still appears once.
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
const BREAKER = "an entry order may not have been cancelled (broker breaker) and may still fill";
// P.101 review 15 — "filled", not "bought"; the plural for 2+ entries.
// P.101 review 16 — updated: "beyond the kill's close(s)" (round 15: "filled
// more after the kill settled it/them").
// P.101 review 17 — updated: "beyond what was closed for its trade / their
// trades" (round 16: "beyond the kill's close(s)").
const FILLED_GENERIC = "an entry filled beyond what was closed for its trade; not closed";
const FILLED_GENERIC_PLURAL = "entries filled beyond what was closed for their trades; not closed";
// P.101 review 15 — an unfilled entry order the kill could not cancel.
// P.101 review 17 — updated: "was not confirmed cancelled" (round 15/16:
// "could not be cancelled"); an accepted cancel can leave it working.
const UNCANCELLED = "an unfilled entry order was not confirmed cancelled and may still fill";
// P.101 review 16 — this install's entry orders of no open trade, and an
// open-order list the kill could not read.
// P.101 review 19 — updated: "may still be working" (round 16-18: "was left
// working"); its cancel may not have ended it.
const PARTIAL = "a partly filled entry order with no open trade may still be working";
const PARTIAL_R18 = "a partly filled entry order with no open trade was left working";
// P.101 review 19 — the one still-working entry's latest read failed.
const REST_UNREAD = "it could not be read (fills unknown)";
const FILLED_UNOWNED = "an entry order filled with no open trade (not closed by the kill)";
const UNREAD = "the open-order list could not be read";
// P.101 review 17 — an open trade's unfilled entry not confirmed cancelled;
// an entry order of no open trade unread after the cancel; a closed trade's
// entry order the kill could not read.
const PENDING_UNFILLED = "an unfilled entry order of an open trade was not confirmed cancelled";
// P.101 review 18 — updated: "was not confirmed cancelled or read" (round 17:
// "could not be read"); a failed, timed-out or unsent cancel is read too.
const RESIDUAL_UNREAD =
  "an entry order with no open trade was not confirmed cancelled or read (may have filled)";
const RESIDUAL_UNREAD_R17 = "an entry order with no open trade could not be read (may have filled)";
// P.101 review 18 — shares past a trade closed outside the kill.
const ELSEWHERE_3 = "3 shares an entry filled beyond its trade may still be held (closed outside the kill)";
const FILLS_UNREAD = "the entry order of a closed trade could not be read";
const TAIL = "— check OPEN POSITIONS and your broker";
const ORDERS = " (including its open orders)";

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

/** Render one incomplete-kill row; its detail, checked for OPEN ORDERS page-wide. */
function renderKill(payload: Record<string, unknown>): string {
  setItems([killRow(payload)]);
  const { container } = render(<DecisionFeed />);
  expect(container.textContent ?? "").not.toMatch(/OPEN ORDERS/);
  return detail();
}

beforeEach(() => {
  try {
    localStorage.clear();
  } catch {
    /* ignore */
  }
  setItems([]);
});

describe("DecisionFeed — P.101 review 14 incomplete kill", () => {
  // P.101 review 15 — updated: "filled", not "bought".
  // P.101 review 16 — updated: "beyond the kill's close" (round 15: "after
  // the kill settled it"); the shares are measured against the kill's close.
  // P.101 review 17 — updated: "beyond what was closed for its trade" (round
  // 16: "beyond the kill's close"); the trade's legs or another path may have
  // closed it, not the kill.
  it("1 share an entry filled beyond what was closed for its trade: 'was not closed'", () => {
    const d = renderKill({
      unverified: 1,
      pending_entries_rest_filled: 1,
      pending_entries_rest_filled_shares: 1,
    });
    expect(d).toBe(
      `1 unconfirmed · 1 share an entry filled beyond what was closed for its trade was not closed ${TAIL}`,
    );
    expect(d).not.toContain(ORDERS);
    expect(d).not.toMatch(/bought|settled|the kill's close/);
  });

  // P.101 review 15 — updated: "filled", not "bought".
  // P.101 review 16 — updated: "beyond the kill's close".
  // P.101 review 17 — updated: "beyond what was closed for its trade".
  it("3 shares an entry filled beyond what was closed for its trade: 'were not closed'", () => {
    const d = renderKill({
      unverified: 2,
      timeouts: 1,
      pending_entries_rest_filled: 1,
      pending_entries_rest_filled_shares: 3,
    });
    expect(d).toBe(
      `2 unconfirmed · 1 timed out · 3 shares an entry filled beyond what was closed for its trade were not closed ${TAIL}`,
    );
    expect(d).not.toContain(FILLED_GENERIC);
    expect(d).not.toMatch(/bought|settled|the kill's close/);
  });

  // P.101 review 15 — new: two entries filled after the kill settled them.
  // P.101 review 16 — updated: "5 shares 2 entries filled beyond the kill's
  // closes" (the entry count is named; round 15: "5 shares entries filled
  // after the kill settled them").
  // P.101 review 17 — updated: "... beyond what was closed for their trades"
  // (round 16: "beyond the kill's closes"); the entry count is still named.
  it("5 shares two entries filled beyond what was closed for their trades: '2 entries ... their trades'", () => {
    const d = renderKill({
      unverified: 2,
      pending_entries_rest_filled: 2,
      pending_entries_rest_filled_shares: 5,
    });
    expect(d).toBe(
      `2 unconfirmed · 5 shares 2 entries filled beyond what was closed for their trades were not closed ${TAIL}`,
    );
    expect(d).not.toMatch(/an entry|its trade|settled|bought|the kill's close/);
    expect(d).not.toContain(ORDERS);
  });

  it.each([
    ["missing", undefined],
    ["0", 0],
    ["not a number", "abc"],
  ])(
    "only pending_entries_rest_filled set (share count %s): the generic form",
    (_label, shares) => {
      const payload: Record<string, unknown> = { unverified: 1, pending_entries_rest_filled: 1 };
      if (shares !== undefined) payload.pending_entries_rest_filled_shares = shares;
      const d = renderKill(payload);
      // P.101 review 15 — updated: "an entry filled more" (round 14: "bought").
      // P.101 review 16 — updated: "an entry filled beyond the kill's close;
      // not closed" (round 15: "filled more after the kill settled it").
      // P.101 review 17 — updated: "an entry filled beyond what was closed
      // for its trade; not closed" (round 16: "beyond the kill's close").
      expect(d).toBe(`1 unconfirmed · ${FILLED_GENERIC} ${TAIL}`);
      expect(d).not.toMatch(/\d+ shares? (an entry|entries)/);
      expect(d).not.toMatch(/bought|settled|the kill's close/);
    },
  );

  // P.101 review 15 — new: two entries, no usable share count.
  // P.101 review 16 — updated: "entries filled beyond the kill's closes".
  // P.101 review 17 — updated: "entries filled beyond what was closed for
  // their trades" (round 16: "beyond the kill's closes").
  it("only pending_entries_rest_filled set to 2: the plural generic form", () => {
    const d = renderKill({ unverified: 2, pending_entries_rest_filled: 2 });
    expect(d).toBe(`2 unconfirmed · ${FILLED_GENERIC_PLURAL} ${TAIL}`);
    expect(d).not.toContain(FILLED_GENERIC);
    expect(d).not.toMatch(/settled|the kill's close/);
  });

  // P.101 review 15 — replaced round 14's "an unowned partly filled entry adds
  // the rest bit and the open-orders clause" with a pin of the field's
  // absence (round 15 no longer counted or sent it).
  // P.101 review 16 — updated: round 16 counts it again (a partly filled
  // entry order of this install with no open trade, left working), and the
  // row gives it its own bit, not the rest bit, plus the open-orders clause
  // (the rest of that order may still fill). Round 15 mapped it to nothing.
  // P.101 review 19 — updated: the bit says "may still be working" (round
  // 16-18: "was left working"); still its own bit and the clause.
  it("residual_entries_partially_filled (back in round 16): its own bit and the open-orders clause", () => {
    const d = renderKill({ unverified: 1, residual_entries_partially_filled: 1 });
    expect(d).toBe(`1 unconfirmed · ${PARTIAL} ${TAIL}${ORDERS}`);
    expect(d).not.toContain(REST);
    expect(d).not.toContain(PARTIAL_R18);
    expect(d).not.toMatch(/left working/);
    expect(d.split(ORDERS)).toHaveLength(2);
  });

  // P.101 review 15 — new: an unfilled entry the kill could not cancel.
  // P.101 review 17 — updated: "was not confirmed cancelled" (round 15/16:
  // "could not be cancelled"); still the open-orders clause.
  it("an unfilled entry order the kill did not confirm cancelled: its bit and the open-orders clause", () => {
    const d = renderKill({ unverified: 1, residual_entries_uncancelled: 1 });
    expect(d).toBe(`1 unconfirmed · ${UNCANCELLED} ${TAIL}${ORDERS}`);
    expect(d).not.toContain(REST);
    expect(d).not.toMatch(/could not be cancelled/);
  });

  it("a still-working entry rest: the rest bit, and open orders at the broker", () => {
    const d = renderKill({ unverified: 1, pending_entries_rest_working: 1 });
    expect(d).toBe(`1 unconfirmed · ${REST} ${TAIL}${ORDERS}`);
  });

  it("an entry the breaker kept the kill from cancelling: the new breaker wording", () => {
    const d = renderKill({
      unverified: 2,
      breaker_open: true,
      pending_entries_breaker_refused: 1,
    });
    expect(d).toBe(`2 unconfirmed · broker breaker open · ${BREAKER} ${TAIL}${ORDERS}`);
    expect(d).not.toContain("an entry cancel was refused by the broker breaker");
  });

  // P.101 review 15 — updated: every entry field round 15 sends, so
  // residual_entries_uncancelled (its bit after the rest bit, before the
  // filled shares) in place of the removed residual_entries_partially_filled;
  // the filled-shares bit says "filled".
  // P.101 review 16 — updated: every entry field round 16 sends, so also
  // residual_entries_partially_filled, residual_entries_filled_unowned and
  // open_orders_unread (their bits in that order, after the uncancelled bit
  // and before the filled shares); the filled-shares bit says "beyond the
  // kill's close" (round 15: "after the kill settled it").
  // P.101 review 17 — updated: every entry field round 17 sends, so also
  // pending_entries_unfilled_uncancelled (its bit right after the
  // uncancelled bit), residual_entries_unread and entry_fills_unread (their
  // bits after the filled-unowned bit, before the unread list); the
  // uncancelled bit says "was not confirmed cancelled" (round 16: "could not
  // be cancelled") and the filled-shares bit "beyond what was closed for its
  // trade" (round 16: "beyond the kill's close"). The clause still once.
  // P.101 review 18 — updated: the residual-unread bit says "was not
  // confirmed cancelled or read" (round 17: "could not be read"), and every
  // entry field round 18 sends, so also closed_elsewhere_fills_unconfirmed
  // (1) with its 3 shares: "3 shares an entry filled beyond its trade may
  // still be held (closed outside the kill)", last, after the filled shares.
  // The clause still once.
  // P.101 review 19 — updated: the partial bit says "may still be working"
  // (round 16-18: "was left working"), and every entry field round 19 sends,
  // so also pending_entries_rest_working_unread (1, of the 1 working entry):
  // "it could not be read (fills unknown)", right after the rest bit. The
  // clause still once.
  it("every entry field at once: breaker, rest, rest unread, uncancelled, open trade's unfilled, partial, filled unowned, residual unread, closed trade's entry unread, unread list, filled shares, shares past a trade closed elsewhere; the clause once", () => {
    const d = renderKill({
      unverified: 11,
      pending_entries_breaker_refused: 1,
      pending_entries_rest_working: 1,
      pending_entries_rest_working_unread: 1,
      residual_entries_uncancelled: 1,
      pending_entries_unfilled_uncancelled: 1,
      residual_entries_partially_filled: 1,
      residual_entries_filled_unowned: 1,
      residual_entries_unread: 1,
      entry_fills_unread: 1,
      open_orders_unread: 1,
      pending_entries_rest_filled: 1,
      pending_entries_rest_filled_shares: 2,
      closed_elsewhere_fills_unconfirmed: 1,
      closed_elsewhere_fills_unconfirmed_shares: 3,
    });
    expect(d).toBe(
      `11 unconfirmed · ${BREAKER} · ${REST} · ${REST_UNREAD} · ${UNCANCELLED} · ${PENDING_UNFILLED} · ${PARTIAL} · ${FILLED_UNOWNED} · ${RESIDUAL_UNREAD} · ${FILLS_UNREAD} · ${UNREAD} · 2 shares an entry filled beyond what was closed for its trade were not closed · ${ELSEWHERE_3} ${TAIL}${ORDERS}`,
    );
    expect(d.split(REST)).toHaveLength(2);
    expect(d.split(REST_UNREAD)).toHaveLength(2);
    expect(d.split(UNCANCELLED)).toHaveLength(2);
    expect(d.split(PENDING_UNFILLED)).toHaveLength(2);
    expect(d.split(PARTIAL)).toHaveLength(2);
    expect(d).not.toMatch(/left working/);
    expect(d.split(RESIDUAL_UNREAD)).toHaveLength(2);
    expect(d).not.toContain(RESIDUAL_UNREAD_R17);
    expect(d.split(FILLS_UNREAD)).toHaveLength(2);
    expect(d.split(ELSEWHERE_3)).toHaveLength(2);
    expect(d.split(ORDERS)).toHaveLength(2);
  });

  it("control — no entry field set (zeros included): no entry bit, no open-orders clause", () => {
    const d = renderKill({
      unverified: 2,
      timeouts: 1,
      not_attempted: 1,
      budget_expired: true,
      pending_entries_breaker_refused: 0,
      pending_entries_rest_working: 0,
      // P.101 review 15 — round 15's residual field.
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

function holdRow(id: number, action: string, payload: Record<string, unknown>): AuditItem {
  return { id, ts: "2026-09-21T14:00:00", action, user: "system", payload };
}

describe("DecisionFeed — P.101 review 14 sleeve holds", () => {
  // P.101 review 15 — updated: the Strategy Lab slider only. The app has no
  // unlock control, and an API unlock ends the hold only depending on the
  // saved pre-lock sleeve (the backend's note says so); round 14's "an unlock
  // also ends it" is gone.
  it("a held lock: the Strategy Lab slider (a new lock) ends the hold; no unlock is named", () => {
    setItems([holdRow(1, LOCK, { strategy_id: "RSI2_REVERSION", raw: "nan", applied_pct: 0.0 })]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(/RSI2_REVERSION held at 0% — its saved sleeve lock is not a usable number/),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Set its sleeve with the Strategy Lab slider (a new lock) to end the hold."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/an unlock also ends it/)).toBeNull();
    expect(screen.queryByText(/unlock/i)).toBeNull();
    expect(screen.queryByText(/\(that saves a new lock\)/)).toBeNull();
  });

  // P.101 review 15 — updated: "A weekly reallocation that sizes this
  // strategy re-derives the cut; until then it stays at 0%." Round 14 said a
  // strategy the next reallocation does not size stays at 0% until the next
  // relaunch; the relaunch outcome is qualified in the backend's note (LIVE's
  // long-only posture keeps the 0), so the row no longer promises it.
  // P.101 review 16 — updated: the row states the relaunch outcome with its
  // qualification: "...re-derives the cut; one that stops sizing it lets it
  // return to its design sleeve at the next relaunch (a LIVE long-only
  // exclusion keeps it at 0%). ..." Round 15's "until then it stays at 0%"
  // is gone (a strategy the reallocator stops sizing does not stay at 0%).
  it("a held cut: a reallocation that sizes it re-derives the cut; one that stops sizing it returns to design at the next relaunch", () => {
    setItems([
      holdRow(2, TARGET, { strategy_id: "MOMENTUM_BREAKOUT", raw: "'x'", applied_pct: 0.0 }),
    ]);
    render(<DecisionFeed />);
    expect(
      screen.getByText(
        /MOMENTUM_BREAKOUT held at 0% — its saved reallocator cut is not a usable number/,
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "A weekly reallocation that sizes this strategy re-derives the cut; one that stops sizing it lets it return to its design sleeve at the next relaunch (a LIVE long-only exclusion keeps it at 0%). A drawdown-throttle recovery can also change it.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/until then it stays at 0%/)).toBeNull();
    expect(screen.queryByText(/until the next relaunch/)).toBeNull();
    expect(screen.queryByText(/The next weekly reallocation/)).toBeNull();
    expect(screen.queryByText(/or drops it/)).toBeNull();
  });
});
