/**
 * RiskArc (P.94 review fix) — the daily-loss gauge reads a FRACTION.
 *
 * `/api/health/breaker` reports `loss_pct` as a signed fraction of
 * starting equity: -0.05 means -5%, and DailyLossBreaker's own
 * TIER_THRESHOLDS compare against -0.02 .. -0.10. This gauge's scale is
 * in percent. Reading the fraction as a percent made the primary risk
 * instrument under-read by 100x: a real -5% day (FLATTEN, positions
 * being liquidated) pinned the needle at zero, printed "-0.05%", and
 * reported every tier including KILL as "clear".
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../lib/hooks/useHealthSummary", () => ({
  useHealthSummary: () => ({ data: undefined }),
}));

const getMock = vi.fn();
vi.mock("../../lib/api", () => ({ api: { get: (...a: unknown[]) => getMock(...a) } }));

import { RiskArc } from "./RiskArc";

async function renderArc() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const r = render(
    <QueryClientProvider client={qc}>
      <RiskArc />
    </QueryClientProvider>,
  );
  // The readout lives in the twin table; the SVG itself is aria-hidden.
  fireEvent.click(await screen.findByRole("button", { name: /TABLE/ }));
  return r;
}

describe("RiskArc", () => {
  beforeEach(() => {
    getMock.mockReset();
  });

  it("renders a -5% day as −5.00%, not −0.05%", async () => {
    getMock.mockResolvedValue({ status: "ok", tier: "FLATTEN", loss_pct: -0.05 });
    await renderArc();
    // The twin table carries the readout; the SVG is aria-hidden.
    expect(await screen.findByText("−5.00%")).toBeTruthy();
    expect(screen.queryByText("−0.05%")).toBeNull();
  });

  it("marks every crossed tier REACHED at a real -5% loss", async () => {
    getMock.mockResolvedValue({ status: "ok", tier: "FLATTEN", loss_pct: -0.05 });
    await renderArc();
    await screen.findByText("−5.00%");
    // WARN (-2), PAUSE (-3) and FLATTEN (-5) are crossed; the two KILL
    // tiers are not. Before the fix EVERY tier read "clear".
    expect(screen.getAllByText("REACHED").length).toBe(3);
  });

  it("carries the enforced KILL_24H tier at -7%", async () => {
    getMock.mockResolvedValue({ status: "ok", tier: "OK", loss_pct: 0 });
    await renderArc();
    expect(await screen.findByText("KILL_24H")).toBeTruthy();
    expect(screen.getByText("KILL_7D")).toBeTruthy();
  });
});
