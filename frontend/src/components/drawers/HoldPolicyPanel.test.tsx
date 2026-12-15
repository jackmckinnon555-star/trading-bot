/**
 * P.98 C — the Settings drawer's hold-policy panel.
 *
 * The operator's decision was to honor registered MULTI_DAY holds "but make
 * that easy to observe in all relevant areas" — which includes being able to
 * CHANGE it here. So the panel has to (a) show the value the engine is
 * actually applying (from /api/health/summary, not a local guess), (b) write
 * through `POST /api/settings/risk-flags` when toggled, (c) say plainly what
 * the setting changes and which strategies it touches, and (d) say that
 * already-open positions keep the horizon they were opened with.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

import { HoldPolicyPanel } from "./SettingsDrawer";

const health: { data: Record<string, unknown> | undefined } = { data: {} };
const flagsQuery: { data: Record<string, unknown> | undefined } = {
  data: undefined,
};
const mutate = vi.fn();
const mutation = { mutate, isPending: false, isError: false };

vi.mock("../../lib/hooks/useHealthSummary", () => ({
  useHealthSummary: () => health,
}));
vi.mock("../../lib/hooks/useRiskFlags", () => ({
  useRiskFlags: () => flagsQuery,
  useSetRiskFlags: () => mutation,
}));

function mount(
  summary: Record<string, unknown> | undefined,
  flags?: Record<string, unknown>,
) {
  health.data = summary;
  flagsQuery.data = flags;
  return render(<HoldPolicyPanel />);
}

beforeEach(() => {
  mutate.mockReset();
  mutation.isPending = false;
  mutation.isError = false;
});

describe("HoldPolicyPanel · P.98 C", () => {
  it("shows the live toggle state and the ceiling it selects", () => {
    mount({
      hold_cap_multi_day_days: 35,
      honor_registered_holds_multi_day: true,
    });
    expect(screen.getByTestId("settings-hold-policy")).toBeTruthy();
    expect(
      screen.getAllByText("honor_registered_holds_multi_day").length,
    ).toBeGreaterThan(0);
    expect(screen.getByText("ON")).toBeTruthy();
    expect(
      screen.getByText(/Hold cap: 35 d \(registered holds honored\)/),
    ).toBeTruthy();
    expect(
      (screen.getByTestId("hold-policy-toggle") as HTMLInputElement).checked,
    ).toBe(true);
  });

  it("shows OFF + the flat cap when the toggle is off", () => {
    mount({
      hold_cap_multi_day_days: 7,
      honor_registered_holds_multi_day: false,
    });
    expect(screen.getByText("OFF")).toBeTruthy();
    expect(
      screen.getByText(/Hold cap: 7 d \(flat platform cap\)/),
    ).toBeTruthy();
    expect(
      (screen.getByTestId("hold-policy-toggle") as HTMLInputElement).checked,
    ).toBe(false);
  });

  it("says UNKNOWN rather than guessing before anything loads", () => {
    mount(undefined);
    expect(screen.getByText("UNKNOWN")).toBeTruthy();
    expect(screen.getByText(/Hold cap: —/)).toBeTruthy();
    // Nothing known yet — the control must not invite a write.
    expect(
      (screen.getByTestId("hold-policy-toggle") as HTMLInputElement).disabled,
    ).toBe(true);
  });

  it("falls back to the settings endpoint before the first health poll", () => {
    mount(
      {},
      {
        honor_registered_holds_multi_day: true,
        hold_cap_multi_day_days: 35,
        hold_cap_default_days: 7,
        operator_set: false,
      },
    );
    expect(screen.getByText("ON")).toBeTruthy();
    expect(
      screen.getByText(/Hold cap: 35 d \(registered holds honored\)/),
    ).toBeTruthy();
  });

  it("prefers the ENGINE's value over the settings endpoint when they differ", () => {
    // The engine is what is actually applying the cap; a stale settings
    // read must never be shown as if it were in force.
    mount(
      { honor_registered_holds_multi_day: false, hold_cap_multi_day_days: 7 },
      {
        honor_registered_holds_multi_day: true,
        hold_cap_multi_day_days: 35,
        hold_cap_default_days: 7,
        operator_set: true,
      },
    );
    expect(screen.getByText("OFF")).toBeTruthy();
    expect(
      screen.getByText(/Hold cap: 7 d \(flat platform cap\)/),
    ).toBeTruthy();
  });

  it("writes through when toggled off", () => {
    mount({
      hold_cap_multi_day_days: 35,
      honor_registered_holds_multi_day: true,
    });
    fireEvent.click(screen.getByTestId("hold-policy-toggle"));
    expect(mutate).toHaveBeenCalledWith({
      honor_registered_holds_multi_day: false,
    });
  });

  it("writes through when toggled back on", () => {
    mount({
      hold_cap_multi_day_days: 7,
      honor_registered_holds_multi_day: false,
    });
    fireEvent.click(screen.getByTestId("hold-policy-toggle"));
    expect(mutate).toHaveBeenCalledWith({
      honor_registered_holds_multi_day: true,
    });
  });

  it("disables the control while a save is in flight", () => {
    mutation.isPending = true;
    mount({
      hold_cap_multi_day_days: 35,
      honor_registered_holds_multi_day: true,
    });
    expect(
      (screen.getByTestId("hold-policy-toggle") as HTMLInputElement).disabled,
    ).toBe(true);
  });

  it("says so honestly when the save failed", () => {
    mutation.isError = true;
    const { container } = mount({
      hold_cap_multi_day_days: 35,
      honor_registered_holds_multi_day: true,
    });
    expect(screen.getByRole("alert").textContent ?? "").toMatch(
      /Save failed/,
    );
    expect(container.textContent ?? "").toMatch(
      /the engine kept its current setting/,
    );
  });

  it("names what changes and which strategies are affected", () => {
    const { container } = mount({
      hold_cap_multi_day_days: 35,
      honor_registered_holds_multi_day: true,
    });
    const text = container.textContent ?? "";
    expect(text).toMatch(/QUALITY 30 d/);
    expect(text).toMatch(/CROSS_ASSET 35 d/);
    expect(text).toMatch(/PAIRS 10 d/);
    expect(text).toMatch(/TOM 7 d/);
    expect(text).toMatch(/RSI2 3 d/);
    expect(text).toMatch(/IBS 2 d/);
    expect(text).toMatch(/INTRADAY strategies are unchanged either way/);
    expect(text).toMatch(/VMS stays at 7 d unless/);
    expect(text).toMatch(/vms_max_hold_days/);
  });

  it("states that already-open positions keep their original horizon", () => {
    const { container } = mount({
      hold_cap_multi_day_days: 35,
      honor_registered_holds_multi_day: true,
    });
    expect(container.textContent ?? "").toMatch(
      /already open.*keep the horizon they were opened with/s,
    );
  });

  it("says both engines move together and the choice survives a restart", () => {
    const { container } = mount(
      {
        hold_cap_multi_day_days: 35,
        honor_registered_holds_multi_day: true,
      },
      {
        honor_registered_holds_multi_day: true,
        hold_cap_multi_day_days: 35,
        hold_cap_default_days: 7,
        operator_set: true,
      },
    );
    const text = container.textContent ?? "";
    expect(text).toMatch(/validation book/);
    expect(text).toMatch(/survives a restart/);
    expect(text).toMatch(/OFF applies the flat 7-day platform cap/);
    // The stale "no write-path" claim must be gone.
    expect(text).not.toMatch(/no settings write-path/);
    expect(screen.queryByText("READ-ONLY")).toBeNull();
  });
});
