/**
 * P.98 H — parity pin for the header's "Whole account (previous view)".
 *
 * Recorded BEFORE PnlHeader was split into a this-system view and the
 * whole-account view. With the scope set to "account" the header must render
 * exactly the markup it rendered before the split, so these snapshots are
 * never regenerated (`-u`) as part of that change.
 *
 * Fixtures avoid locale-dependent labels (baseline_since, equity_as_of) so the
 * recorded markup does not depend on the machine's time zone.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/react";
import type { AccountPnl } from "../../lib/hooks/useAccount";

let accountData: AccountPnl | undefined;
let kpiData: Record<string, unknown> | undefined;
let curveData: { ts: string; bot: number; spy: number; qqq: number }[] | undefined;

vi.mock("../../lib/hooks/useAccount", () => ({
  useAccount: () => ({ data: accountData }),
}));
vi.mock("../../lib/hooks/useKpis", () => ({
  useKpis: () => ({ data: kpiData }),
}));
vi.mock("../../lib/hooks/useEquityCurve", () => ({
  useEquityCurve: () => ({ data: curveData }),
}));

import { PnlHeader } from "./PnlHeader";

const SCOPE_KEY = "tra:header-pnl-scope";

beforeEach(() => {
  localStorage.setItem(SCOPE_KEY, "account");
  accountData = undefined;
  kpiData = { realized_pnl: 0, unrealized_pnl: 0, trades: 0 };
  curveData = [];
});

afterEach(() => {
  localStorage.removeItem(SCOPE_KEY);
});

describe("PnlHeader — whole-account scope renders the pre-split markup", () => {
  it("live account with bot + validation lines, shared key, sparkline", () => {
    accountData = {
      available: true,
      equity: 92_069.43,
      baseline: 92_620.22,
      total_pnl: -550.79,
      today_pnl: -113.24,
      open_positions: 3,
      realized_today: 40,
      unrealized_open: -12.5,
      bot_today: 27.5,
      baseline_realized_today: 105,
      baseline_realized_total: 982,
      combined_today: 132.5,
      own_open_positions: 1,
      shared_key: true,
      ts: "x",
    };
    curveData = [
      { ts: "a", bot: -100, spy: 0, qqq: 0 },
      { ts: "b", bot: -300, spy: 0, qqq: 0 },
      { ts: "c", bot: -550.79, spy: 0, qqq: 0 },
    ];
    const { container } = render(<PnlHeader />);
    expect(container.innerHTML).toMatchSnapshot();
  });

  it("live, flat, own key, one position, no validation book", () => {
    accountData = {
      available: true,
      equity: 100_000,
      baseline: 100_000,
      total_pnl: 0,
      today_pnl: 0,
      open_positions: 1,
      realized_today: 0,
      unrealized_open: 0,
      bot_today: 0,
      own_open_positions: 1,
      shared_key: false,
      ts: "x",
    };
    const { container } = render(<PnlHeader />);
    expect(container.innerHTML).toMatchSnapshot();
  });

  it("stale broker read shows last-known + reconnecting", () => {
    accountData = {
      available: true,
      stale: true,
      equity: 101_500,
      baseline: 100_000,
      total_pnl: 1_500,
      today_pnl: 0,
      open_positions: 0,
      realized_today: 42,
      bot_today: 42,
      equity_as_of: null,
      equity_source: "last_known",
      ts: "x",
    };
    const { container } = render(<PnlHeader />);
    expect(container.innerHTML).toMatchSnapshot();
  });

  it("no broker falls back to today's KPI line", () => {
    accountData = {
      available: false,
      equity: 0,
      baseline: 0,
      total_pnl: 0,
      today_pnl: 0,
      open_positions: 0,
      ts: "x",
    };
    kpiData = { realized_pnl: 12.5, unrealized_pnl: 2.5, trades: 3 };
    const { container } = render(<PnlHeader />);
    expect(container.innerHTML).toMatchSnapshot();
  });

  it("nothing loaded yet", () => {
    accountData = undefined;
    kpiData = undefined;
    curveData = undefined;
    const { container } = render(<PnlHeader />);
    expect(container.innerHTML).toMatchSnapshot();
  });
});
