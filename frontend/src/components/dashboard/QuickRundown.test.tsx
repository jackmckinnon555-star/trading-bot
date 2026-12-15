/**
 * P.99 — the rundown's headline tile follows the header's scope switch: this
 * system's result today by default (never the unscoped KPI total), the whole
 * account's when Settings → Header P/L says so.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { PNL_SCOPE_KEY } from "../../lib/hooks/usePnlScope";

let modeCurrent = "PAPER";
let systemPnl: Record<string, unknown>;
let accountData: Record<string, unknown> | undefined;

vi.mock("../../lib/hooks/useMode", () => ({
  useMode: () => ({ data: { current: modeCurrent } }),
}));
vi.mock("../../lib/hooks/useKpis", () => ({
  useKpis: () => ({
    data: {
      trades: 2,
      win_rate: 50,
      profit_factor: 1.5,
      max_drawdown_pct: 0,
      realized_pnl: 999,
      unrealized_pnl: 1,
    },
  }),
}));
vi.mock("../../lib/hooks/useTrades", () => ({
  useTrades: () => ({ data: [] }),
}));
vi.mock("../../lib/hooks/useSymbolBars", () => ({
  useActiveSymbols: () => ({ data: { symbols: [] } }),
  useSymbolBars: () => ({ data: { bars: [] } }),
}));
vi.mock("../../lib/hooks/useSystemPnl", () => ({
  useSystemPnl: () => systemPnl,
}));
vi.mock("../../lib/hooks/useAccount", () => ({
  useAccount: () => ({ data: accountData }),
}));
vi.mock("../charts/SymbolCandleChart", () => ({
  SymbolCandleChart: () => null,
}));

import { QuickRundown } from "./QuickRundown";

beforeEach(() => {
  modeCurrent = "PAPER";
  systemPnl = { today: 27.5, todayClosedCount: 3 };
  accountData = { available: true, today_pnl: -113.24, shared_key: true };
});

afterEach(() => {
  localStorage.removeItem(PNL_SCOPE_KEY);
});

describe("QuickRundown headline tile", () => {
  it("shows this system's result today by default, never the KPI total", () => {
    const { container } = render(<QuickRundown />);
    expect(screen.getByText("This system · today")).toBeInTheDocument();
    expect(container.textContent).toContain("+$27.50");
    expect(container.textContent).toContain("3 closed today");
    expect(container.textContent).not.toContain("$1,000.00");
  });

  it("marks DEMO closes as virtual", () => {
    modeCurrent = "DEMO";
    const { container } = render(<QuickRundown />);
    expect(container.textContent).toContain("3 closed today (virtual)");
  });

  it("an unknown result reads —, never $0", () => {
    systemPnl = { today: null, todayClosedCount: 0 };
    const { container } = render(<QuickRundown />);
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    expect(container.textContent).not.toContain("$0.00");
  });

  it("whole-account scope shows the account's move today, marked when the key is shared", () => {
    localStorage.setItem(PNL_SCOPE_KEY, "account");
    const { container } = render(<QuickRundown />);
    expect(screen.getByText("Whole account · today")).toBeInTheDocument();
    expect(container.textContent).toContain("-$113.24");
    expect(container.textContent).toContain("shared key");
    expect(container.textContent).not.toContain("+$27.50");
  });
});
