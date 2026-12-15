/** P.77.C3 — glossary smoke: every entry is plain English, and lookups are
 * case-insensitive. */
import { describe, expect, it } from "vitest";

import { GLOSSARY, defineTerm } from "./glossary";

describe("glossary", () => {
  it("has the ~15 core terms with non-trivial definitions", () => {
    expect(Object.keys(GLOSSARY).length).toBeGreaterThanOrEqual(15);
    for (const [term, def] of Object.entries(GLOSSARY)) {
      expect(def.length, term).toBeGreaterThan(40);
    }
  });

  it("looks up case-insensitively and returns undefined for unknowns", () => {
    expect(defineTerm("Sharpe")).toContain("risk");
    expect(defineTerm("DSR")).toContain("luck");
    expect(defineTerm("not-a-term")).toBeUndefined();
  });

  it("never promises performance (honesty guard)", () => {
    for (const def of Object.values(GLOSSARY)) {
      expect(def.toLowerCase()).not.toMatch(/guarantee|risk-free|can't lose/);
    }
  });
});
