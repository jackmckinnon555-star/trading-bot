/**
 * P.41.C N5 — FixThisButton unit tests.
 */
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { FixThisButton, buildFixRequestText } from "./FixThisButton";

describe("FixThisButton", () => {
  it("dispatches tra:open-drawer with drawer=support on click", () => {
    const spy = vi.fn();
    window.addEventListener("tra:open-drawer", spy);
    render(<FixThisButton context={{ source: "toast", endpoint: "/api/x" }} />);
    fireEvent.click(screen.getByRole("button"));
    expect(spy).toHaveBeenCalledOnce();
    const detail = (spy.mock.calls[0]?.[0] as CustomEvent).detail;
    expect(detail.drawer).toBe("support");
    window.removeEventListener("tra:open-drawer", spy);
  });

  it("dispatches tra:support-prefill with a context-shaped request text", () => {
    const spy = vi.fn();
    window.addEventListener("tra:support-prefill", spy);
    render(
      <FixThisButton
        context={{
          source: "panel-error",
          endpoint: "/api/strategies/MOMENTUM_V2",
          status: 502,
          message: "Bad Gateway",
        }}
      />,
    );
    fireEvent.click(screen.getByRole("button"));
    expect(spy).toHaveBeenCalledOnce();
    const text = (spy.mock.calls[0]?.[0] as CustomEvent).detail.requestText;
    expect(text).toContain("/api/strategies/MOMENTUM_V2");
    expect(text).toContain("502");
    expect(text).toContain("Bad Gateway");
    window.removeEventListener("tra:support-prefill", spy);
  });

  it("buildFixRequestText returns a non-empty diagnostic string", () => {
    const t = buildFixRequestText({ source: "manual", message: "x" });
    expect(t.length).toBeGreaterThan(20);
    expect(t).toContain("Diagnose");
  });
});
