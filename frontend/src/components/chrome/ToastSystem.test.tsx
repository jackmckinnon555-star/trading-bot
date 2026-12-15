/**
 * P.37 §B1 — Toast system tests.
 *
 * Covers:
 *   - error/info/success/warn enqueue + render
 *   - queue cap = 5 (oldest drops first)
 *   - auto-dismiss after 8s for non-persistent
 *   - persist:true survives the auto-dismiss window
 *   - dismiss(id) removes a specific entry
 */
import { describe, expect, it, beforeEach, vi } from "vitest";
import { render, screen, act } from "@testing-library/react";

import { ToastSystem, _toastCardStyle } from "./ToastSystem";
import { toast } from "../../lib/toast";


describe("Toast system", () => {
  beforeEach(() => {
    toast._reset();
  });

  it("renders nothing when the queue is empty", () => {
    const { container } = render(<ToastSystem />);
    // Portal targets document.body, but with no entries the system
    // returns null; ToastSystem itself renders nothing.
    expect(container.firstChild).toBeNull();
    expect(screen.queryByTestId("toast-system")).toBeNull();
  });

  it("error toast appears with assertive aria-live", async () => {
    render(<ToastSystem />);
    await act(async () => {
      toast.error("boom");
    });
    const region = screen.getByTestId("toast-system");
    expect(region).toBeInTheDocument();
    const alert = region.querySelector('[aria-live="assertive"]');
    expect(alert).not.toBeNull();
    expect(alert!.textContent).toContain("boom");
  });

  it("Esc leaves a persistent toast alone", async () => {
    // The app's Escape hotkey calls preventDefault first; Esc must still work.
    const hotkey = (e: KeyboardEvent) => e.preventDefault();
    window.addEventListener("keydown", hotkey);
    render(<ToastSystem />);
    await act(async () => {
      toast.info("routine");
      toast.error("kill not confirmed", { persist: true });
    });
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", cancelable: true }));
    });
    expect(toast._peek().map((t) => t.message)).toEqual(["kill not confirmed"]);
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", cancelable: true }));
    });
    expect(toast._peek().map((t) => t.message)).toEqual(["kill not confirmed"]);
    window.removeEventListener("keydown", hotkey);
  });

  it("queue caps at 5 — 6th push drops the oldest", async () => {
    render(<ToastSystem />);
    await act(async () => {
      for (let i = 1; i <= 6; i++) toast.info(`msg-${i}`);
    });
    const peek = toast._peek();
    expect(peek.length).toBe(5);
    // First message (msg-1) should have been dropped.
    expect(peek.some((t) => t.message === "msg-1")).toBe(false);
    expect(peek.some((t) => t.message === "msg-6")).toBe(true);
  });

  it("auto-dismisses non-persistent toast after 8s", async () => {
    vi.useFakeTimers();
    try {
      render(<ToastSystem />);
      await act(async () => {
        toast.info("fades");
      });
      expect(toast._peek().length).toBe(1);
      await act(async () => {
        vi.advanceTimersByTime(9000);
      });
      expect(toast._peek().length).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("persist:true toast survives the 8s window", async () => {
    vi.useFakeTimers();
    try {
      render(<ToastSystem />);
      const id = await act(async () => toast.error("sticky", { persist: true }));
      expect(toast._peek().length).toBe(1);
      await act(async () => {
        vi.advanceTimersByTime(15000);
      });
      expect(toast._peek().length).toBe(1);
      // Manual dismiss still works.
      await act(async () => toast.dismiss(id));
      expect(toast._peek().length).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  // P.38 F1 — the tone-color is communicated via a 3px left border;
  // the long-form `borderLeft` MUST come AFTER the `border` shorthand
  // in inline-style iteration order so the shorthand doesn't clobber
  // it in real browsers. We assert key insertion order on the pure
  // _toastCardStyle helper.
  it("toast card style declares borderLeft AFTER border shorthand (F1 regression guard)", () => {
    const style = _toastCardStyle("error");
    expect(style.borderLeft).toMatch(/^3px solid/);
    expect(style.border).toMatch(/^1px solid/);
    const keys = Object.keys(style);
    const borderIdx = keys.indexOf("border");
    const borderLeftIdx = keys.indexOf("borderLeft");
    expect(borderIdx).toBeGreaterThanOrEqual(0);
    expect(borderLeftIdx).toBeGreaterThan(borderIdx);
  });

  // P.38 F8 — each toast carries an aria-label so screen readers
  // announce the message instead of generic "status".
  it("toast cards expose aria-label with the message", async () => {
    render(<ToastSystem />);
    await act(async () => {
      toast.warn("aria-warn");
    });
    expect(
      screen.getByLabelText(/aria-warn/i),
    ).toBeInTheDocument();
  });

  it("dismiss(id) removes a specific entry", async () => {
    render(<ToastSystem />);
    let idA = 0;
    let idB = 0;
    let idC = 0;
    await act(async () => {
      idA = toast.info("a");
      idB = toast.info("b");
      idC = toast.info("c");
    });
    expect(toast._peek().length).toBe(3);
    await act(async () => toast.dismiss(idB));
    const remaining = toast._peek().map((t) => t.id);
    expect(remaining).toEqual([idA, idC]);
  });
});
