/**
 * P.95 P1e — the Help drawer's "Safety controls" section must describe the
 * gates the code actually implements.
 *
 * The pre-real-money audit found two overstatements here. Both made a
 * control sound MORE absolute than it is, which is the dangerous direction:
 * an operator who believes a gate cannot be bypassed does not go looking
 * for the button that bypasses it.
 *
 *   1. DailyLossBreaker — "Tripped automatically; can't be overridden."
 *      The KILL_24H / KILL_7D tiers write a kill flag, and that flag IS
 *      operator-clearable via `POST /api/live-trading/clear-kill-flag`
 *      (backend/app/api/live_lock.py). This very drawer advertises the
 *      "Clear flag" button three sections down.
 *
 *   2. PromotionGate — "A strategy is ineligible for live capital until…".
 *      It is OVERRIDABLE: `guarded_enable(override=True, typed=<sid>)`
 *      arms the strategy past a failing gate and writes a CRITICAL
 *      `LIVE_PROMOTION_OVERRIDE` audit row
 *      (backend/app/modules/strategies/live_enable.py).
 *
 * These assertions pin the CLASS of defect — an absolute claim about a
 * control that has an operator escape hatch — not the exact sentences.
 */
import { describe, expect, it } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

import { HelpDrawer } from "./HelpDrawer";

function openSafety() {
  render(<HelpDrawer open={true} onClose={() => {}} />);
  // The section is collapsed on first open; click its header button.
  fireEvent.click(screen.getByRole("button", { name: /safety controls/i }));
}

describe("HelpDrawer · Safety controls copy", () => {
  it("describes the DailyLossBreaker kill flag as operator-clearable, not un-overridable", () => {
    openSafety();
    const row = screen.getByText(/Five tiers:/).textContent ?? "";

    // The tiers themselves are unchanged facts.
    expect(row).toMatch(/-2%/);
    expect(row).toMatch(/-10%/);

    // The false absolute must be gone.
    expect(row).not.toMatch(/can'?t be overridden/i);
    expect(row).not.toMatch(/cannot be overridden/i);

    // …and replaced by the truth: automatic trip, deliberate audited clear.
    expect(row).toMatch(/automatic/i);
    expect(row).toMatch(/clear/i);
    expect(row).toMatch(/audit/i);
  });

  it("describes PromotionGate as overridable with a typed confirmation + CRITICAL audit", () => {
    openSafety();
    const row = screen.getByText(/paper-consistency gate/i).textContent ?? "";

    // The criteria themselves are unchanged facts.
    expect(row).toMatch(/30\+? days/i);
    expect(row).toMatch(/50%/);

    // The false absolute must be gone.
    expect(row).not.toMatch(/ineligible/i);

    // …and replaced by the real escape hatch, named so it can be searched
    // for in the audit log.
    expect(row).toMatch(/override/i);
    expect(row).toMatch(/type/i);
    expect(row).toMatch(/LIVE_PROMOTION_OVERRIDE/);
  });

  it("keeps no absolute 'cannot be overridden' claim anywhere in the safety section", () => {
    openSafety();
    const section = screen
      .getByRole("button", { name: /safety controls/i })
      .closest("section");
    const text = section?.textContent ?? "";
    expect(text.length).toBeGreaterThan(200); // guard: the section did open
    expect(text).not.toMatch(/can'?t be overridden/i);
    expect(text).not.toMatch(/cannot be overridden/i);
    expect(text).not.toMatch(/ineligible/i);
  });
});
