/**
 * useAppearance (P.94) — persistence, sync, and the classic invariant.
 *
 * The load-bearing test here is `classic never sets data-world`. The world
 * token blocks also declare nine variables `tokens.css` never defined
 * (`--bg-app` alone has 49 uses), so if the attribute ever leaked into the
 * classic shell the default design would visibly change.
 */
import { beforeEach, describe, expect, it } from "vitest";

import {
  VIEW_SHELL_KEY,
  VIEW_WORLD_KEY,
  applyAppearance,
  readAppearance,
  writeAppearance,
} from "./useAppearance";

describe("useAppearance", () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute("data-view");
    document.documentElement.removeAttribute("data-world");
  });

  it("defaults to the classic shell", () => {
    expect(readAppearance()).toEqual({ shell: "classic", world: "swiss" });
  });

  it("round-trips a shell + world choice", () => {
    writeAppearance({ shell: "instrument", world: "phosphor" });
    expect(readAppearance()).toEqual({
      shell: "instrument",
      world: "phosphor",
    });
  });

  it("falls back to classic + swiss on garbage input", () => {
    localStorage.setItem(VIEW_SHELL_KEY, "not-a-shell");
    localStorage.setItem(VIEW_WORLD_KEY, "not-a-world");
    expect(readAppearance()).toEqual({ shell: "classic", world: "swiss" });
  });

  it("NEVER sets data-world in the classic shell", () => {
    // Start from a world so we can prove the attribute is removed, not
    // merely never added.
    applyAppearance({ shell: "instrument", world: "night" });
    expect(document.documentElement.getAttribute("data-world")).toBe("night");

    applyAppearance({ shell: "classic", world: "night" });
    expect(document.documentElement.getAttribute("data-world")).toBeNull();
    expect(document.documentElement.getAttribute("data-view")).toBeNull();
  });

  it("stamps data-view + data-world in the instrument shell", () => {
    applyAppearance({ shell: "instrument", world: "print" });
    expect(document.documentElement.getAttribute("data-view")).toBe(
      "instrument",
    );
    expect(document.documentElement.getAttribute("data-world")).toBe("print");
  });

  it("keeps the remembered world while sitting in classic", () => {
    // Choosing a world then returning to classic should not forget it.
    writeAppearance({ shell: "instrument", world: "daylight" });
    writeAppearance({ shell: "classic", world: "daylight" });
    expect(readAppearance().world).toBe("daylight");
    expect(document.documentElement.getAttribute("data-world")).toBeNull();
  });
});
