import { describe, expect, it } from "vitest";
import { criticalToastForFrame } from "./criticalToasts";

const kill = (extra: Record<string, unknown>) =>
  criticalToastForFrame("HEALTH", { event: "KILL_SWITCH", reason: "DAILY_LOSS_5PCT", ...extra });

describe("criticalToastForFrame", () => {
  it("toasts an automated kill the moment it engages", () => {
    expect(criticalToastForFrame("HEALTH", { event: "KILL_SWITCH_ENGAGING", reason: "drawdown_kill: 0.52" })).toEqual({
      tone: "error",
      message: "Kill switch engaged (drawdown_kill: 0.52): new entries are blocked and this system's positions are being closed.",
      persist: true,
      key: "kill:drawdown_kill: 0.52",
    });
  });

  it("replaces the engaging toast with the confirmed outcome, which may auto-dismiss", () => {
    const t = kill({ orders_canceled: 2, positions_closed: 3, own_rows: 3, unverified: 0, complete: true });
    expect(t?.key).toBe("kill:DAILY_LOSS_5PCT");
    expect(t?.persist).toBe(false);
    expect(t?.message).toContain("3 close order(s) sent, 2 order(s) cancelled");
    expect(t?.message).not.toMatch(/position\(s\) closed/);
  });

  it("never reads an incomplete flatten as a clean one", () => {
    const t = kill({ orders_canceled: 0, positions_closed: 3, own_rows: 1, unverified: 1, complete: false });
    expect(t).toEqual({
      tone: "error",
      message: "Kill switch flatten NOT confirmed (DAILY_LOSS_5PCT): 1 position(s) not confirmed closed (3 close order(s) sent, 0 order(s) cancelled). Check open positions.",
      persist: true,
      key: "kill:DAILY_LOSS_5PCT",
    });
    expect(kill({ positions_closed: 2, orders_canceled: 0, unverified: null, complete: false })?.message)
      .toContain("could not be confirmed");
    // An older backend sends no `complete`: not assumed clean.
    expect(kill({ positions_closed: 2, orders_canceled: 0 })?.message).toContain("result isn't known");
  });

  it("says when a flatten was interrupted", () => {
    const t = kill({ interrupted: true, unverified: null, complete: false });
    expect(t).toMatchObject({ tone: "error", persist: true, key: "kill:DAILY_LOSS_5PCT" });
    expect(t?.message).toContain("interrupted before it finished");
  });

  it("does not repeat a kill the operator pressed", () => {
    expect(criticalToastForFrame("HEALTH", { event: "KILL_SWITCH_ENGAGING", reason: "operator_kill_via_ui" })).toBeNull();
    expect(criticalToastForFrame("HEALTH", { event: "KILL_SWITCH", reason: "operator_kill_via_ui", complete: false })).toBeNull();
  });

  it("toasts breaker tiers as one escalating toast", () => {
    expect(criticalToastForFrame("HEALTH", { event: "DAILY_LOSS_BREAKER", tier: "PAUSE", loss_pct: -0.0312, actions: ["engine_paused"] }))
      .toEqual({ tone: "error", message: "Daily-loss breaker PAUSE at -3.12% today: new entries are paused. See the breaker banner.", persist: true, key: "breaker" });
    const flatten = criticalToastForFrame("HEALTH", { event: "DAILY_LOSS_BREAKER", tier: "FLATTEN", loss_pct: -0.0512, actions: ["kill_engaged"] });
    expect(flatten).toMatchObject({ tone: "error", persist: true, key: "breaker" });
    expect(flatten?.message).toContain("new entries are blocked");
    const demo = criticalToastForFrame("HEALTH", { event: "DAILY_LOSS_BREAKER", tier: "KILL_24H", loss_pct: -0.071, actions: ["kill_engaged", "kill_skipped_demo"] });
    expect(demo).toMatchObject({ tone: "error", persist: true, key: "breaker" });
    expect(demo?.message).toBe("Daily-loss breaker KILL_24H at -7.10% today: new entries are paused. DEMO: the kill switch was not engaged. See the breaker banner.");
    expect(criticalToastForFrame("HEALTH", { event: "DAILY_LOSS_BREAKER", tier: "WARN", loss_pct: -0.021 }))
      .toEqual({ tone: "warn", message: "Daily-loss breaker WARN at -2.10% today.", persist: false });
    expect(criticalToastForFrame("HEALTH", { event: "DAILY_LOSS_BREAKER", tier: "OK", loss_pct: 0 })).toBeNull();
  });

  it("ignores the old action names nobody publishes, other topics and junk", () => {
    expect(criticalToastForFrame("HEALTH", { action: "BREAKER_FIRED" })).toBeNull();
    expect(criticalToastForFrame("LOGS", { event: "KILL_SWITCH", reason: "x" })).toBeNull();
    expect(criticalToastForFrame("HEALTH", null)).toBeNull();
    expect(criticalToastForFrame("HEALTH", "KILL_SWITCH")).toBeNull();
  });
});
