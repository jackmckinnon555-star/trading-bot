/**
 * P.98 C — the badge popover's HOLD CAP row.
 *
 * "Hold cap: 35 d (registered holds honored)" when the operator's toggle is
 * on, "7 d (flat platform cap)" when it is off. This is the header-level
 * answer to "how long can any position ride right now?", read straight from
 * /api/health/summary — never inferred.
 */
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { SystemStatusBadge, holdCapLabel } from "./SystemStatusBadge";

const summary: Record<string, unknown> = {
  status: "ok",
  ts: "2026-09-10T12:00:00Z",
  overall: "green",
  reasons: [],
  engine_running: true,
  paused: false,
  kill_switch_engaged: false,
  breaker_tier: "OK",
  breaker_loss_pct: null,
  strategies_armed: 8,
  errors_1h: 0,
  warnings_1h: 0,
  last_trade_ago_s: 60,
  data_source: "live",
  most_recent_bar_age_s: 10,
  clock_skew_s: 0,
  internet_ok: true,
  internet_last_check: null,
  db_size_mb: 12,
  wiring: { status: "ok", gaps: 0, acknowledged: 0 },
  open_incidents: 0,
  hold_cap_multi_day_days: 35,
  honor_registered_holds_multi_day: true,
};

vi.mock("../../lib/api", () => ({
  api: { get: vi.fn(async () => summary) },
}));

async function openPopover() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <SystemStatusBadge />
    </QueryClientProvider>,
  );
  fireEvent.click(await screen.findByLabelText("Open system status details"));
}

describe("holdCapLabel", () => {
  it("names the ceiling AND why it is the ceiling", () => {
    expect(holdCapLabel(35, true)).toBe("35 d (registered holds honored)");
    expect(holdCapLabel(7, false)).toBe("7 d (flat platform cap)");
  });

  it("renders an em-dash rather than guessing on an older backend", () => {
    expect(holdCapLabel(null, true)).toBe("—");
    expect(holdCapLabel(undefined, undefined)).toBe("—");
  });
});

describe("SystemStatusBadge · hold cap row", () => {
  it("shows the 35-day ceiling while registered holds are honored", async () => {
    summary.hold_cap_multi_day_days = 35;
    summary.honor_registered_holds_multi_day = true;
    await openPopover();
    expect(await screen.findByText("Hold cap")).toBeTruthy();
    expect(
      screen.getByText("35 d (registered holds honored)"),
    ).toBeTruthy();
  });

  it("shows the flat 7-day cap when the toggle is off", async () => {
    summary.hold_cap_multi_day_days = 7;
    summary.honor_registered_holds_multi_day = false;
    await openPopover();
    expect(await screen.findByText("7 d (flat platform cap)")).toBeTruthy();
  });
});
