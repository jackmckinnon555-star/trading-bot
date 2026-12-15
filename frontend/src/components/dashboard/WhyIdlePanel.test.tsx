/**
 * P.63.B — WhyIdlePanel tests.
 *
 * Renders only when the health summary carries a derived idle_reason; the
 * detail text + remedy hint surface per reason.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { HealthSummary } from "../../lib/hooks/useHealthSummary";

let summary: Partial<HealthSummary> | undefined;

vi.mock("../../lib/hooks/useHealthSummary", () => ({
  useHealthSummary: () => ({ data: summary, error: null }),
}));

import { WhyIdlePanel } from "./WhyIdlePanel";

describe("WhyIdlePanel", () => {
  it("renders nothing when idle_reason is null (actively trading)", () => {
    summary = { idle_reason: null, idle_detail: null };
    const { container } = render(<WhyIdlePanel />);
    expect(container.firstChild).toBeNull();
  });

  it("renders the paused reason with detail + remedy", () => {
    summary = {
      idle_reason: "paused",
      idle_detail: "Paused by operator — press Resume to continue.",
    };
    render(<WhyIdlePanel />);
    expect(screen.getByTestId("why-idle-panel")).toBeTruthy();
    expect(screen.getByText(/Paused by operator/)).toBeTruthy();
    expect(screen.getByText(/Resume in the Status card/)).toBeTruthy();
  });

  it("renders the all-locked reason", () => {
    summary = {
      idle_reason: "all_locked",
      idle_detail:
        "Every strategy is LOCKED ($0) — none is placing paper capital right now.",
    };
    render(<WhyIdlePanel />);
    expect(screen.getByText(/Every strategy is LOCKED/)).toBeTruthy();
  });
});
