/**
 * P.99 — an already-open window reloads once onto a new release: never for a
 * dev checkout, never twice for the same release, never while a dialog is open.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderHook } from "@testing-library/react";

let health: { data?: { app_version?: string | null }; dataUpdatedAt: number } = {
  dataUpdatedAt: 0,
};

vi.mock("./useHealthSummary", () => ({
  useHealthSummary: () => health,
}));

import {
  RELOADED_FOR_KEY,
  useReloadOnVersionChange,
} from "./useReloadOnVersionChange";

function poll(version: string | null, at: number) {
  health = {
    data: version === null ? undefined : { app_version: version },
    dataUpdatedAt: at,
  };
}

beforeEach(() => {
  window.sessionStorage.clear();
  poll(null, 0);
});

afterEach(() => {
  document.querySelectorAll("[data-test-dialog]").forEach((n) => n.remove());
});

describe("useReloadOnVersionChange", () => {
  it("reloads once when the running release changes", () => {
    const reload = vi.fn();
    poll("p50.0", 1);
    const { rerender } = renderHook(() => useReloadOnVersionChange(reload));
    expect(reload).not.toHaveBeenCalled();

    poll("p50.1", 2);
    rerender();
    expect(reload).toHaveBeenCalledTimes(1);
    expect(window.sessionStorage.getItem(RELOADED_FOR_KEY)).toBe("p50.1");

    poll("p50.1", 3);
    rerender();
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("does nothing while the release stays the same", () => {
    const reload = vi.fn();
    poll("p50.0", 1);
    const { rerender } = renderHook(() => useReloadOnVersionChange(reload));
    poll("p50.0", 2);
    rerender();
    expect(reload).not.toHaveBeenCalled();
  });

  it("never reloads twice for the same release (a page that came back still behind)", () => {
    window.sessionStorage.setItem(RELOADED_FOR_KEY, "p50.1");
    const reload = vi.fn();
    poll("p50.0", 1);
    const { rerender } = renderHook(() => useReloadOnVersionChange(reload));
    poll("p50.1", 2);
    rerender();
    expect(reload).not.toHaveBeenCalled();
  });

  it("ignores a source checkout's dev version", () => {
    const reload = vi.fn();
    poll("dev", 1);
    const { rerender } = renderHook(() => useReloadOnVersionChange(reload));
    poll("p50.1", 2);
    rerender();
    poll("dev", 3);
    rerender();
    expect(reload).not.toHaveBeenCalled();
  });

  it("waits while a dialog is open, then reloads on the next poll", () => {
    const reload = vi.fn();
    poll("p50.0", 1);
    const { rerender } = renderHook(() => useReloadOnVersionChange(reload));

    const dialog = document.createElement("div");
    dialog.setAttribute("aria-modal", "true");
    dialog.setAttribute("data-test-dialog", "");
    document.body.appendChild(dialog);
    poll("p50.1", 2);
    rerender();
    expect(reload).not.toHaveBeenCalled();

    dialog.remove();
    poll("p50.1", 3);
    rerender();
    expect(reload).toHaveBeenCalledTimes(1);
  });
});
