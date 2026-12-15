/**
 * ResetPnlPanel (P.65 + P.74) — the "Reset total P/L" control.
 *
 * P.74 pins the honest-gating fix: during a transient broker outage the
 * account snapshot falls back to a last-known equity (`available:true,
 * stale:true`). The reset must rebase to LIVE equity, so the control is
 * disabled while stale — it never presents a 30-min-old figure as "current".
 *
 * P.98 H / P.99 — the copy follows the P/L scope: in the default this-system
 * view it says that total restarts from the reset too (and why it may not
 * read exactly $0), including in the success line; the whole-account view
 * keeps the previous copy.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import type { AccountPnl } from "../../lib/hooks/useAccount";
import { PNL_SCOPE_KEY } from "../../lib/hooks/usePnlScope";

let accountData: AccountPnl | undefined;
let resetState = { isPending: false, isSuccess: false, isError: false };

vi.mock("../../lib/hooks/useAccount", () => ({
  useAccount: () => ({ data: accountData }),
  useResetBaseline: () => ({ mutate: vi.fn(), ...resetState }),
}));

import { ResetPnlPanel } from "./ResetPnlPanel";

function getButton() {
  return screen.getByRole("button", { name: /reset total p\/l/i });
}

const LIVE: AccountPnl = {
  available: true,
  stale: false,
  equity: 101_000,
  baseline: 100_000,
  total_pnl: 1_000,
  today_pnl: 0,
  open_positions: 0,
  ts: "x",
};

beforeEach(() => {
  accountData = undefined;
  resetState = { isPending: false, isSuccess: false, isError: false };
});

afterEach(() => {
  localStorage.removeItem(PNL_SCOPE_KEY);
});

describe("ResetPnlPanel", () => {
  it("enables the reset button when the broker read is live", () => {
    accountData = LIVE;
    render(<ResetPnlPanel />);
    expect(getButton()).not.toBeDisabled();
  });

  it("disables reset while the broker read is stale (reconnecting)", () => {
    accountData = {
      available: true,
      stale: true,
      equity: 101_000,
      baseline: 100_000,
      total_pnl: 1_000,
      today_pnl: 0,
      open_positions: 0,
      equity_as_of: "2026-07-08T12:39:00Z",
      equity_source: "last_known",
      ts: "x",
    };
    render(<ResetPnlPanel />);
    const btn = getButton();
    expect(btn).toBeDisabled();
    expect(btn).toHaveAttribute("title", expect.stringMatching(/reconnecting/i));
  });

  it("disables reset when no broker is connected", () => {
    accountData = {
      available: false,
      equity: 0,
      baseline: 0,
      total_pnl: 0,
      today_pnl: 0,
      open_positions: 0,
      ts: "x",
    };
    render(<ResetPnlPanel />);
    expect(getButton()).toBeDisabled();
  });

  it("P.98 H — in the this-system view, says that total restarts from the reset too", () => {
    accountData = LIVE;
    render(<ResetPnlPanel />);
    expect(
      screen.getByText(/this system's P\/L: its total counts from the reset too/),
    ).toBeInTheDocument();
    // P.99 — the lead sentence no longer promises the header reads $0.
    expect(screen.queryByText(/so it starts at \$0 and counts from here/)).not.toBeInTheDocument();
    fireEvent.click(getButton());
    expect(document.body.textContent).toContain("so the whole-account total (now");
  });

  it("P.98 H — the whole-account view keeps the previous copy", () => {
    localStorage.setItem(PNL_SCOPE_KEY, "account");
    accountData = LIVE;
    render(<ResetPnlPanel />);
    expect(screen.queryByText(/this system's P\/L/)).not.toBeInTheDocument();
    fireEvent.click(getButton());
    expect(document.body.textContent).toContain("so the headline (now");
    expect(document.body.textContent).not.toContain("the whole-account total");
  });

  it("P.99 — the success line in the this-system view says this system's total counts from here", () => {
    accountData = LIVE;
    resetState = { isPending: false, isSuccess: true, isError: false };
    render(<ResetPnlPanel />);
    expect(screen.getByRole("status").textContent).toContain(
      "this system's total now counts from here",
    );
    expect(screen.getByRole("status").textContent).not.toContain("$0");
  });

  it("P.99 — the success line in the whole-account view still says $0", () => {
    localStorage.setItem(PNL_SCOPE_KEY, "account");
    accountData = LIVE;
    resetState = { isPending: false, isSuccess: true, isError: false };
    render(<ResetPnlPanel />);
    expect(screen.getByRole("status").textContent).toContain("counting from $0 now");
  });
});
