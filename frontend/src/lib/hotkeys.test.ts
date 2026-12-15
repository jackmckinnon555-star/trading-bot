/**
 * P.41.C N1 — dispatchHotkey synthetic-event helper unit tests.
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { clearHotkeys, dispatchHotkey, setHotkeys } from "./hotkeys";

describe("dispatchHotkey", () => {
  beforeEach(() => clearHotkeys());
  afterEach(() => clearHotkeys());

  it("fires a registered single-key handler", () => {
    let count = 0;
    setHotkeys([
      {
        key: "k",
        group: "CONTROL",
        label: "Kill",
        handler: () => {
          count += 1;
        },
      },
    ]);
    dispatchHotkey("k");
    expect(count).toBe(1);
  });

  it("respects modifiers", () => {
    let plain = 0;
    let combo = 0;
    setHotkeys([
      {
        key: "k",
        group: "OVERLAY",
        label: "Plain k",
        handler: () => {
          plain += 1;
        },
      },
      {
        key: "k",
        ctrl: true,
        group: "OVERLAY",
        label: "Ctrl+k",
        handler: () => {
          combo += 1;
        },
      },
    ]);
    dispatchHotkey("k");
    dispatchHotkey("k", { ctrl: true });
    expect(plain).toBe(1);
    expect(combo).toBe(1);
  });

  // P.41.M — after the migration, every nav/control shortcut requires
  // Ctrl+Shift+letter. A bare letter dispatch must NOT fire a
  // ctrl+shift handler — verifies modifier matching is strict.
  it("Ctrl+Shift handler does not fire on bare-letter dispatch", () => {
    const bare = 0;
    let combo = 0;
    setHotkeys([
      {
        key: "k",
        ctrl: true,
        shift: true,
        group: "CONTROL",
        label: "Ctrl+Shift+K (kill)",
        handler: () => {
          combo += 1;
        },
      },
    ]);
    dispatchHotkey("k");                              // bare — no match
    dispatchHotkey("k", { ctrl: true });              // ctrl only — no match
    dispatchHotkey("k", { shift: true });             // shift only — no match
    expect(bare).toBe(0);
    expect(combo).toBe(0);
    dispatchHotkey("k", { ctrl: true, shift: true }); // exact match
    expect(combo).toBe(1);
  });
});
