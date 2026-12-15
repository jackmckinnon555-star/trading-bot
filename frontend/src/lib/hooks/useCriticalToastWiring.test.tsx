import { renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

let handler: ((frame: { topic: string; seq?: number; payload: unknown }) => void) | null = null;

vi.mock("../ws", () => ({
  subscribeFrames: (h: typeof handler) => {
    handler = h;
    return () => {
      handler = null;
    };
  },
}));

import { toast } from "../toast";
import { useCriticalToastWiring } from "./useCriticalToastWiring";

describe("useCriticalToastWiring", () => {
  beforeEach(() => {
    toast._reset();
    handler = null;
  });

  it("shows one toast per kill incident, replaced by its outcome", () => {
    renderHook(() => useCriticalToastWiring());
    handler!({ topic: "HEALTH", seq: 7, payload: { event: "KILL_SWITCH_ENGAGING", reason: "DAILY_LOSS_5PCT" } });
    handler!({
      topic: "HEALTH",
      seq: 8,
      payload: { event: "KILL_SWITCH", reason: "DAILY_LOSS_5PCT", positions_closed: 1, orders_canceled: 0, unverified: 1, complete: false },
    });
    const q = toast._peek();
    expect(q).toHaveLength(1);
    expect(q[0]?.message).toContain("NOT confirmed");
    expect(q[0]?.persist).toBe(true);
  });

  it("still toasts after a backend restart resets the frame counters", () => {
    renderHook(() => useCriticalToastWiring());
    handler!({ topic: "HEALTH", seq: 5, payload: { event: "DAILY_LOSS_BREAKER", tier: "WARN", loss_pct: -0.02 } });
    handler!({ topic: "HEALTH", seq: 1, payload: { event: "DAILY_LOSS_BREAKER", tier: "PAUSE", loss_pct: -0.031 } });
    expect(toast._peek().map((t) => t.message)).toEqual([
      "Daily-loss breaker WARN at -2.00% today.",
      "Daily-loss breaker PAUSE at -3.10% today: new entries are paused. See the breaker banner.",
    ]);
  });
});
