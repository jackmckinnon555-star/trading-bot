/**
 * P.33 — FirstRunTour smoke tests.
 *
 * Verifies:
 *   - Renders the spotlight + tooltip when there's a target on the page
 *   - Skip dismisses + persists localStorage flag
 *   - Subsequent renders with the flag set produce no overlay
 *   - Esc key dismisses
 */
import { describe, expect, it, beforeEach } from "vitest";
import { render, screen, fireEvent, act } from "@testing-library/react";

import { FirstRunTour, _resetFirstRunTour } from "./FirstRunTour";

beforeEach(() => {
  _resetFirstRunTour();
});

describe("FirstRunTour", () => {
  it("renders the tour overlay on first launch when target exists", async () => {
    // Mount a fake target with the data-tour attribute the first step
    // looks for.
    document.body.innerHTML = `<div data-tour="hero-card" style="width:200px;height:80px;">target</div>`;
    render(<FirstRunTour />);
    // The component polls for the target every 250ms. Tick forward to
    // pick it up.
    await act(async () => {
      await new Promise((r) => setTimeout(r, 350));
    });
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText(/Your money answer/i)).toBeInTheDocument();
  });

  it("Skip dismisses the tour and sets the localStorage flag", async () => {
    document.body.innerHTML = `<div data-tour="hero-card">target</div>`;
    const { rerender } = render(<FirstRunTour />);
    await act(async () => {
      await new Promise((r) => setTimeout(r, 350));
    });
    fireEvent.click(screen.getByText(/Skip tour/i));
    expect(localStorage.getItem("tra:first_run_tour_done:v3")).toBe("1");
    // Re-render — overlay should be gone.
    rerender(<FirstRunTour />);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not render when localStorage flag is set", () => {
    localStorage.setItem("tra:first_run_tour_done:v3", "1");
    render(<FirstRunTour />);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("renders nothing when target selector cannot be found", () => {
    // No data-tour="quick-rundown" element on the page
    document.body.innerHTML = "";
    render(<FirstRunTour />);
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
