/**
 * P.92 — the badge popover's wiring + incidents rows.
 *
 * The honesty pins: "unknown" (before the first wiring check) is rendered
 * as unknown — never as OK — and the two acknowledged deferred gaps are
 * VISIBLE next to the OK, not hidden inside it.
 */
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { SystemStatusBadge } from "./SystemStatusBadge";

const summary: Record<string, unknown> = {
  status: "ok",
  ts: "2026-08-20T12:00:00Z",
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
  wiring: { status: "ok", gaps: 0, acknowledged: 2 },
  open_incidents: 0,
};

vi.mock("../../lib/api", () => ({
  api: { get: vi.fn(async () => summary) },
}));

function mount() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <SystemStatusBadge />
    </QueryClientProvider>,
  );
}

describe("SystemStatusBadge · P.92 rows", () => {
  it("shows wiring OK with the acknowledged count visible, and 0 incidents", async () => {
    mount();
    // the aria-labelled button only exists once the summary loaded
    fireEvent.click(
      await screen.findByLabelText("Open system status details"),
    );
    expect(await screen.findByText(/OK · 2 acknowledged/)).toBeTruthy();
    expect(screen.getByText(/0 open/)).toBeTruthy();
  });

  it("renders gap and incident counts when present", async () => {
    summary.wiring = { status: "gaps", gaps: 3, acknowledged: 2 };
    summary.open_incidents = 4;
    mount();
    fireEvent.click(
      await screen.findByLabelText("Open system status details"),
    );
    expect(await screen.findByText(/3 gaps/)).toBeTruthy();
    expect(screen.getByText(/4 open/)).toBeTruthy();
  });

  it("an unchecked wiring state reads as unknown, never OK", async () => {
    summary.wiring = null;
    summary.open_incidents = null;
    mount();
    fireEvent.click(
      await screen.findByLabelText("Open system status details"),
    );
    expect(await screen.findByText("unknown")).toBeTruthy();
    expect(screen.queryByText(/OK · /)).toBeNull();
  });
});

describe("SystemStatusBadge · P.106 plain-English reasons", () => {
  // The dead end this closes: the hero card said "check the SYSTEM badge",
  // and the badge printed "· wiring gaps 1" — a machine code that names no
  // actual problem. The backend already carried the sentence.
  it("names the wiring gap instead of printing its code", async () => {
    summary.overall = "amber";
    summary.reasons = ["wiring_gaps_1"];
    summary.wiring = {
      status: "gaps",
      gaps: 1,
      acknowledged: 0,
      detail: [
        {
          key: "alert_channel_verified",
          label: "a verified alert channel can reach the operator",
          reason:
            "no alert channel has been verified - CRITICAL events reach the dashboard and the audit log only.",
          severity: "amber",
        },
      ],
    };
    mount();
    fireEvent.click(await screen.findByLabelText("Open system status details"));
    const block = await screen.findByTestId("system-badge-reasons");
    expect(block.textContent).toContain("No alert channel is verified");
    expect(block.textContent).not.toContain("wiring gaps 1");
    // The raw codes stay reachable for debugging, just not shouted.
    expect(block.getAttribute("title")).toBe("wiring_gaps_1");
  });
});
