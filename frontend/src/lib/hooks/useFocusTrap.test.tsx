/**
 * P.64.B — useFocusTrap tests (modal focus containment + restore).
 */
import { useRef } from "react";
import { describe, expect, it } from "vitest";
import { fireEvent, render } from "@testing-library/react";

import { useFocusTrap } from "./useFocusTrap";

function Harness({ active }: { active: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  useFocusTrap(ref, active);
  return (
    <div>
      <button data-testid="outside">outside</button>
      <div ref={ref} data-testid="panel">
        <button data-testid="first">first</button>
        <button data-testid="last">last</button>
      </div>
    </div>
  );
}

describe("useFocusTrap", () => {
  it("pulls focus into the panel when activated", () => {
    const { getByTestId } = render(<Harness active />);
    expect(document.activeElement).toBe(getByTestId("first"));
  });

  it("wraps Tab from the last focusable back to the first", () => {
    const { getByTestId } = render(<Harness active />);
    getByTestId("last").focus();
    fireEvent.keyDown(document, { key: "Tab" });
    expect(document.activeElement).toBe(getByTestId("first"));
  });

  it("wraps Shift+Tab from the first focusable to the last", () => {
    const { getByTestId } = render(<Harness active />);
    getByTestId("first").focus();
    fireEvent.keyDown(document, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(getByTestId("last"));
  });

  it("restores focus to the trigger when deactivated", () => {
    const { getByTestId, rerender } = render(<Harness active={false} />);
    const trigger = getByTestId("outside");
    trigger.focus();
    expect(document.activeElement).toBe(trigger);

    rerender(<Harness active />);
    expect(document.activeElement).toBe(getByTestId("first"));

    rerender(<Harness active={false} />);
    expect(document.activeElement).toBe(trigger);
  });
});
