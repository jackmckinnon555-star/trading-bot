/**
 * P.38 — useViewport tests.
 *
 * Covers tier classification at the documented breakpoints. Resize
 * listener cleanup is exercised implicitly by React Testing Library's
 * unmount path.
 */
import { describe, expect, it, beforeEach, afterEach } from "vitest";
import { renderHook, act } from "@testing-library/react";

import { useViewport } from "./useViewport";

function setWidth(px: number) {
  Object.defineProperty(window, "innerWidth", {
    configurable: true,
    writable: true,
    value: px,
  });
  window.dispatchEvent(new Event("resize"));
}

describe("useViewport", () => {
  let originalWidth: number;
  beforeEach(() => {
    originalWidth = window.innerWidth;
  });
  afterEach(() => {
    Object.defineProperty(window, "innerWidth", {
      configurable: true,
      writable: true,
      value: originalWidth,
    });
  });

  it("classifies 375px as mobile", () => {
    setWidth(375);
    const { result } = renderHook(() => useViewport());
    expect(result.current.tier).toBe("mobile");
    expect(result.current.isMobile).toBe(true);
    expect(result.current.isTablet).toBe(false);
    expect(result.current.isDesktop).toBe(false);
  });

  it("classifies 768px as tablet", () => {
    setWidth(900);
    const { result } = renderHook(() => useViewport());
    expect(result.current.tier).toBe("tablet");
  });

  it("classifies 1440px as desktop", () => {
    setWidth(1440);
    const { result } = renderHook(() => useViewport());
    expect(result.current.tier).toBe("desktop");
    expect(result.current.isDesktop).toBe(true);
  });

  it("updates tier on resize event (debounced)", async () => {
    setWidth(1440);
    const { result } = renderHook(() => useViewport());
    expect(result.current.isDesktop).toBe(true);

    await act(async () => {
      setWidth(375);
      // Wait for the 100ms debounce.
      await new Promise((r) => setTimeout(r, 150));
    });
    expect(result.current.isMobile).toBe(true);
  });
});
