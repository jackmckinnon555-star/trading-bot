/**
 * P.77.C2 — Simple/Advanced view mode: simple default, persistence,
 * cross-component sync via CustomEvent.
 */
import { afterEach, describe, expect, it } from "vitest";
import { act, renderHook } from "@testing-library/react";
import {
  VIEW_MODE_KEY,
  readViewMode,
  useViewMode,
  writeViewMode,
} from "./useViewMode";

afterEach(() => {
  localStorage.removeItem(VIEW_MODE_KEY);
});

describe("useViewMode", () => {
  it("defaults to simple for everyone (operator decision)", () => {
    expect(readViewMode()).toBe("simple");
    const { result } = renderHook(() => useViewMode());
    expect(result.current[0]).toBe("simple");
  });

  it("persists and round-trips advanced", () => {
    const { result } = renderHook(() => useViewMode());
    act(() => result.current[1]("advanced"));
    expect(result.current[0]).toBe("advanced");
    expect(localStorage.getItem(VIEW_MODE_KEY)).toBe("advanced");
    expect(readViewMode()).toBe("advanced");
  });

  it("garbage in storage falls back to simple", () => {
    localStorage.setItem(VIEW_MODE_KEY, "banana");
    expect(readViewMode()).toBe("simple");
  });

  it("syncs across hook instances via the CustomEvent", () => {
    const a = renderHook(() => useViewMode());
    const b = renderHook(() => useViewMode());
    act(() => a.result.current[1]("advanced"));
    // b never called its setter — it hears the event.
    expect(b.result.current[0]).toBe("advanced");
    act(() => writeViewMode("simple"));
    expect(a.result.current[0]).toBe("simple");
    expect(b.result.current[0]).toBe("simple");
  });
});
