/**
 * P.41.C N2 — MilestoneTour unit tests.
 *
 * Note: the component uses setTimeout for selector retries; tests
 * use vi.useFakeTimers + advanceTimersByTime to flush deterministic.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import { MilestoneTour } from "./MilestoneTour";
import { fireMilestone, resetAllMilestones } from "../../lib/milestones";

beforeEach(() => {
  vi.useFakeTimers();
  // Provide targets the tour can anchor to.
  document.body.innerHTML = `
    <div data-tour="drawer-support" style="width:32px;height:32px;"></div>
    <div data-tour="drawer-lab" style="width:32px;height:32px;"></div>
    <div data-tour="status-card" style="width:32px;height:32px;"></div>
  `;
  resetAllMilestones();
});

afterEach(() => {
  vi.useRealTimers();
  document.body.innerHTML = "";
  resetAllMilestones();
});

describe("MilestoneTour", () => {
  it("renders nothing when no milestone has been fired", () => {
    render(<MilestoneTour />);
    expect(screen.queryByTestId("milestone-tour")).toBeNull();
  });

  it("does not re-render when milestone has already been seen", () => {
    localStorage.setItem("tra:milestone:agent-q", "1");
    render(<MilestoneTour />);
    act(() => {
      fireMilestone("agent-q");
      vi.advanceTimersByTime(500);
    });
    expect(screen.queryByTestId("milestone-tour")).toBeNull();
  });

  it("fireMilestone is a no-op for already-seen milestones", () => {
    const spy = vi.fn();
    window.addEventListener("tra:milestone", spy);
    localStorage.setItem("tra:milestone:agent-q", "1");
    fireMilestone("agent-q");
    expect(spy).not.toHaveBeenCalled();
    window.removeEventListener("tra:milestone", spy);
  });

  it("fireMilestone dispatches the event when milestone is unseen", () => {
    const spy = vi.fn();
    window.addEventListener("tra:milestone", spy);
    fireMilestone("paper-unlock");
    expect(spy).toHaveBeenCalledOnce();
    window.removeEventListener("tra:milestone", spy);
  });
});
