/**
 * AnnunciatorStrip (P.94 review fix) — absent health is UNKNOWN, not OK.
 *
 * Every field defaulted optimistic, so a health query that had not landed
 * (or had failed) painted a full green all-clear: green lamp, "SYSTEM
 * GREEN", "DATA LIVE", "BREAKER OK", "KILL OFF". That inverts the
 * three-state degradation ladder the strip exists to implement — absent
 * data must read as unknown, never as good.
 */
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

const healthMock = vi.fn();
vi.mock("../../lib/hooks/useHealthSummary", () => ({
  useHealthSummary: () => healthMock(),
}));
vi.mock("../../lib/hooks/useMode", () => ({
  useMode: () => ({ data: { current: "PAPER" } }),
}));
vi.mock("../../lib/hooks/useStrategies", () => ({
  useStrategies: () => ({ data: { strategies: [] } }),
}));

import { AnnunciatorStrip } from "./AnnunciatorStrip";

describe("AnnunciatorStrip", () => {
  it("reads UNKNOWN when health has not landed", () => {
    healthMock.mockReturnValue({ data: undefined });
    render(<AnnunciatorStrip />);
    expect(screen.getByText(/SYSTEM UNKNOWN/)).toBeTruthy();
    expect(screen.getByText(/DATA/).textContent).toContain("UNKNOWN");
    expect(screen.queryByText(/SYSTEM GREEN/)).toBeNull();
    expect(screen.queryByText(/DATA LIVE/)).toBeNull();
  });

  it("reads the real state once health lands", () => {
    healthMock.mockReturnValue({
      data: {
        overall: "green",
        breaker_tier: "OK",
        kill_switch_engaged: false,
        data_source: "live",
        feed_degraded: false,
      },
    });
    render(<AnnunciatorStrip />);
    expect(screen.getByText(/SYSTEM GREEN/)).toBeTruthy();
    expect(screen.getByText(/DATA/).textContent).toContain("LIVE");
    expect(screen.getByText(/KILL/).textContent).toContain("OFF");
  });
});
