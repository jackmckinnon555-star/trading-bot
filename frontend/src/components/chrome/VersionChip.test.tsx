/**
 * P.90 B8 — VersionChip tests.
 *
 * The header chip shows the running release from /api/health/summary and
 * turns amber (with an explicit tooltip) when a newer local installer
 * exists but isn't the running build.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { HealthSummary } from "../../lib/hooks/useHealthSummary";

let summary: Partial<HealthSummary> | undefined;

vi.mock("../../lib/hooks/useHealthSummary", () => ({
  useHealthSummary: () => ({ data: summary, error: null }),
}));

import { VersionChip } from "./VersionChip";

describe("VersionChip", () => {
  it("renders nothing before the first summary arrives", () => {
    summary = undefined;
    const { container } = render(<VersionChip />);
    expect(container.firstChild).toBeNull();
  });

  it("renders the running version as a muted chip", () => {
    summary = {
      app_version: "p48.2",
      newest_installer_version: null,
      update_available: false,
    };
    render(<VersionChip />);
    expect(screen.getByText("p48.2")).toBeTruthy();
    const pill = screen.getByRole("status");
    expect(pill.getAttribute("title")).toBe("Running version p48.2");
    expect(pill.className).not.toContain("chip--warn");
  });

  it("goes amber and names both versions when an update is available", () => {
    summary = {
      app_version: "p48.2",
      newest_installer_version: "p48.3",
      update_available: true,
    };
    render(<VersionChip />);
    const chip = screen.getByTestId("version-chip");
    expect(chip.textContent).toContain("p48.2 → p48.3");
    const pill = screen.getByRole("status");
    expect(pill.className).toContain("chip--warn");
    expect(pill.getAttribute("title")).toMatch(
      /Update: p48\.3 available \(you're on p48\.2\)/,
    );
    // P.99 — no developer folder: recipients never have a dist/.
    expect(pill.getAttribute("title")).not.toContain("dist/");
  });
});
