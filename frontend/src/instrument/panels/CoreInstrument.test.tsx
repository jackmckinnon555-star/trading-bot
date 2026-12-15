/**
 * P.99 — the instrument view's hero follows the header's scope switch, and an
 * unknown figure reads "—" (not the $0.00 that signed() / useDamped() would
 * make of a missing value).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { PNL_SCOPE_KEY } from "../../lib/hooks/usePnlScope";

let systemPnl: Record<string, unknown>;
let headline: Record<string, unknown>;

vi.mock("../../lib/hooks/useSystemPnl", () => ({
  useSystemPnl: () => systemPnl,
}));
vi.mock("../../lib/hooks/useHeadlinePnl", () => ({
  useHeadlinePnl: () => headline,
}));
vi.mock("../../lib/hooks/useEquityCurve", () => ({
  useEquityCurve: () => ({ data: [] }),
}));

import { CoreInstrument } from "./CoreInstrument";

beforeEach(() => {
  systemPnl = {
    today: 27.5,
    total: 1234.5,
    sinceLabel: "Sep 3",
    stale: false,
    todayClosedCount: 2,
  };
  headline = {
    accountLive: true,
    today: -113.24,
    total: -550.79,
    stale: false,
    asOfLabel: null,
    hasBaseline: false,
    baselineToday: 0,
    baselineTotal: 0,
    baselineSinceLabel: null,
    trades: 4,
  };
});

afterEach(() => {
  localStorage.removeItem(PNL_SCOPE_KEY);
});

function hero(container: HTMLElement): string | null | undefined {
  return container.querySelector(".ins-hero")?.textContent;
}

describe("CoreInstrument", () => {
  it("this system (the default): the hero is this system's result today", () => {
    const { container } = render(<CoreInstrument />);
    expect(screen.getByText("This system today")).toBeInTheDocument();
    expect(hero(container)).toBe("+$27.50");
    expect(container.textContent).toContain("This system since Sep 3");
    expect(container.textContent).toContain("+$1,234.50");
    expect(container.textContent).toContain("30-DAY TRACE · WHOLE ACCOUNT");
  });

  it("an unknown result reads —, never $0.00", () => {
    systemPnl = { ...systemPnl, today: null, total: null };
    const { container } = render(<CoreInstrument />);
    expect(hero(container)).toBe("—");
    expect(container.querySelector(".ins-sub b")?.textContent).toBe("—");
  });

  it("whole-account scope: the hero is the whole account's move today", () => {
    localStorage.setItem(PNL_SCOPE_KEY, "account");
    const { container } = render(<CoreInstrument />);
    expect(screen.getByText("Whole account today")).toBeInTheDocument();
    expect(hero(container)).toBe("−$113.24");
    expect(container.textContent).toContain("Whole account total");
  });

  it("the table names both books and labels the trace as the whole account's", () => {
    render(<CoreInstrument />);
    fireEvent.click(screen.getByRole("button", { name: /TABLE/ }));
    expect(screen.getByText("This system today")).toBeInTheDocument();
    expect(screen.getByText("This system total (since Sep 3)")).toBeInTheDocument();
    expect(screen.getByText("Whole account today")).toBeInTheDocument();
    expect(screen.getByText("Trace points (30d, whole account)")).toBeInTheDocument();
  });
});
