/**
 * P.38 — LiveTitle keeps document.title on live P&L + mode.
 *
 * P.99 — the figure follows the header's scope: this system's result today by
 * default, the whole account's move when Settings → Header P/L says so. An
 * unknown or zero figure shows "▶", never "$0".
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render } from "@testing-library/react";
import { PNL_SCOPE_KEY, writePnlScope } from "../../lib/hooks/usePnlScope";

let systemToday: number | null = null;
let accountData: Record<string, unknown> | undefined;
let modeData: { current: string } | undefined;

vi.mock("../../lib/hooks/useSystemPnl", () => ({
  useSystemPnl: () => ({ today: systemToday }),
}));
vi.mock("../../lib/hooks/useAccount", () => ({
  useAccount: () => ({ data: accountData }),
}));
vi.mock("../../lib/hooks/useMode", () => ({
  useMode: () => ({ data: modeData }),
}));

import { LiveTitle } from "./LiveTitle";

beforeEach(() => {
  document.title = "TRA Trading";
  systemToday = null;
  accountData = undefined;
  modeData = { current: "DEMO" };
});

afterEach(() => {
  localStorage.removeItem(PNL_SCOPE_KEY);
});

describe("LiveTitle", () => {
  it("renders nothing visually", () => {
    const { container } = render(<LiveTitle />);
    expect(container.firstChild).toBeNull();
  });

  it("leads with this system's result today", () => {
    systemToday = 340;
    render(<LiveTitle />);
    expect(document.title).toMatch(/^\+\$340/);
    expect(document.title).toMatch(/DEMO$/);
  });

  it("shows a loss, without a PAPER suffix", () => {
    systemToday = -72;
    modeData = { current: "PAPER" };
    render(<LiveTitle />);
    expect(document.title).toContain("$72");
    expect(document.title).toMatch(/^-/);
    expect(document.title).not.toMatch(/PAPER$/);
  });

  it("an unknown figure shows ▶, never $0", () => {
    systemToday = null;
    render(<LiveTitle />);
    expect(document.title).toMatch(/^▶/);
    expect(document.title).not.toContain("$0");
    expect(document.title).toMatch(/DEMO$/);
  });

  it("a zero figure shows ▶", () => {
    systemToday = 0;
    render(<LiveTitle />);
    expect(document.title).toMatch(/^▶/);
  });

  it("whole-account scope uses the account's move today, not this system's", () => {
    localStorage.setItem(PNL_SCOPE_KEY, "account");
    systemToday = 500;
    accountData = { available: true, today_pnl: -22 };
    render(<LiveTitle />);
    expect(document.title).toMatch(/^-\$22/);
  });

  it("whole-account scope with no broker shows ▶", () => {
    localStorage.setItem(PNL_SCOPE_KEY, "account");
    accountData = { available: false, today_pnl: 0 };
    render(<LiveTitle />);
    expect(document.title).toMatch(/^▶/);
  });

  it("switching the scope retitles the tab", () => {
    systemToday = 340;
    accountData = { available: true, today_pnl: 12 };
    render(<LiveTitle />);
    expect(document.title).toMatch(/^\+\$340/);
    act(() => writePnlScope("account"));
    expect(document.title).toMatch(/^\+\$12/);
  });
});
