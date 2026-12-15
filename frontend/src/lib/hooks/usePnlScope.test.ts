/**
 * P.98 H — the header P&L scope: "system" by default, persisted, and synced
 * across the header, the Settings panel and the reset panel.
 */
import { afterEach, describe, expect, it } from "vitest";
import { act, renderHook } from "@testing-library/react";
import {
  PNL_SCOPE_KEY,
  readPnlScope,
  usePnlScope,
  writePnlScope,
} from "./usePnlScope";

afterEach(() => {
  localStorage.removeItem(PNL_SCOPE_KEY);
});

describe("usePnlScope", () => {
  it("defaults to this system (operator decision)", () => {
    expect(readPnlScope()).toBe("system");
    const { result } = renderHook(() => usePnlScope());
    expect(result.current[0]).toBe("system");
  });

  it("persists and round-trips the whole-account view", () => {
    const { result } = renderHook(() => usePnlScope());
    act(() => result.current[1]("account"));
    expect(result.current[0]).toBe("account");
    expect(localStorage.getItem(PNL_SCOPE_KEY)).toBe("account");
    expect(readPnlScope()).toBe("account");
  });

  it("garbage in storage falls back to this system", () => {
    localStorage.setItem(PNL_SCOPE_KEY, "everything");
    expect(readPnlScope()).toBe("system");
  });

  it("syncs across hook instances via the CustomEvent", () => {
    const a = renderHook(() => usePnlScope());
    const b = renderHook(() => usePnlScope());
    act(() => a.result.current[1]("account"));
    expect(b.result.current[0]).toBe("account");
    act(() => writePnlScope("system"));
    expect(a.result.current[0]).toBe("system");
    expect(b.result.current[0]).toBe("system");
  });
});
