/**
 * P.77.C2 — the shared dashboard-section registry.
 */
import { describe, expect, it } from "vitest";
import {
  DASHBOARD_SECTIONS,
  advancedSectionCount,
  visibleSections,
} from "./sections";

describe("sections registry", () => {
  it("simple view shows only simple-tier sections, hero first", () => {
    const simple = visibleSections("simple");
    expect(simple.every((s) => s.tier === "simple")).toBe(true);
    expect(simple[0]?.id).toBe("hero");
    // The core money surfaces are all simple-tier.
    const ids = simple.map((s) => s.id);
    for (const required of [
      "hero",
      "rundown",
      "status",
      "today-summary",
      "strategies",
      "positions",
      "equity",
      "reports",
    ]) {
      expect(ids).toContain(required);
    }
  });

  it("advanced view shows everything", () => {
    expect(visibleSections("advanced")).toEqual(DASHBOARD_SECTIONS);
  });

  it("the statistics/internals panels are advanced-tier", () => {
    const byId = new Map(DASHBOARD_SECTIONS.map((s) => [s.id, s.tier]));
    for (const advOnly of [
      "thinking",
      "learning",
      "performance",
      "correlation",
      "attribution",
      "baseline",
      "roi",
    ]) {
      expect(byId.get(advOnly)).toBe("advanced");
    }
  });

  it("fixes the pre-P.77 TOC drift: today-summary + baseline are present", () => {
    const ids = DASHBOARD_SECTIONS.map((s) => s.id);
    expect(ids).toContain("today-summary");
    expect(ids).toContain("baseline");
  });

  it("advancedSectionCount matches the registry", () => {
    expect(advancedSectionCount()).toBe(
      DASHBOARD_SECTIONS.filter((s) => s.tier === "advanced").length,
    );
    expect(advancedSectionCount()).toBeGreaterThan(0);
  });

  it("section ids are unique", () => {
    const ids = DASHBOARD_SECTIONS.map((s) => s.id);
    expect(new Set(ids).size).toBe(ids.length);
  });
});
