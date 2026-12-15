/**
 * P.30 — Learn content data sanity tests.
 *
 * Curriculum content lives in TS so we can statically check shape +
 * constraints. These tests catch authoring mistakes (missing
 * sections, broken cross-references, malformed reference URLs).
 */
import { describe, it, expect } from "vitest";

import {
  GLOSSARY,
  LEARN_SECTIONS,
} from "./learn_content";


describe("learn_content sections", () => {
  it("ships at least the documented 10 sections", () => {
    expect(LEARN_SECTIONS.length).toBeGreaterThanOrEqual(10);
  });

  it("every section has id, title, navLabel, summary, minutes, body", () => {
    for (const s of LEARN_SECTIONS) {
      expect(s.id).toBeTruthy();
      expect(s.title).toBeTruthy();
      expect(s.navLabel).toBeTruthy();
      expect(s.summary).toBeTruthy();
      expect(s.minutes).toBeGreaterThan(0);
      expect(Array.isArray(s.body)).toBe(true);
    }
  });

  it("has unique section ids", () => {
    const ids = LEARN_SECTIONS.map((s) => s.id);
    const unique = new Set(ids);
    expect(unique.size).toBe(ids.length);
  });

  it("includes critical sections by id", () => {
    const ids = new Set(LEARN_SECTIONS.map((s) => s.id));
    for (const required of [
      "overview",
      "day-trading-101",
      "four-tier-learning",
      "strategies",
      "risk-survival",
      "statistics",
      "compliance-tax",
      "how-to-use",
      "recommended-reading",
      "glossary",
    ]) {
      expect(ids.has(required)).toBe(true);
    }
  });

  it("recommended-reading has at least 10 references with valid URL/DOI/SSRN", () => {
    const reading = LEARN_SECTIONS.find((s) => s.id === "recommended-reading");
    expect(reading).toBeDefined();
    const refsBlock = reading!.body.find((b) => b.kind === "refs");
    expect(refsBlock).toBeDefined();
    if (refsBlock && refsBlock.kind === "refs") {
      expect(refsBlock.items.length).toBeGreaterThanOrEqual(10);
      for (const ref of refsBlock.items) {
        expect(ref.title).toBeTruthy();
        // Each ref must carry at least one resolvable identifier.
        const hasResolver = Boolean(ref.doi || ref.ssrn || ref.url);
        expect(hasResolver).toBe(true);
      }
    }
  });
});


describe("learn_content glossary", () => {
  it("ships with at least 30 terms", () => {
    expect(GLOSSARY.length).toBeGreaterThanOrEqual(30);
  });

  it("every term has a definition", () => {
    for (const g of GLOSSARY) {
      expect(g.term).toBeTruthy();
      expect(g.definition).toBeTruthy();
      expect(g.definition.length).toBeGreaterThan(15);
    }
  });

  it("seeAlso cross-references resolve to existing sections", () => {
    const sectionIds = new Set(LEARN_SECTIONS.map((s) => s.id));
    for (const g of GLOSSARY) {
      if (g.seeAlso) {
        expect(sectionIds.has(g.seeAlso)).toBe(true);
      }
    }
  });

  it("glossary is alphabetized", () => {
    const sorted = [...GLOSSARY].sort((a, b) => a.term.localeCompare(b.term));
    for (let i = 0; i < GLOSSARY.length; i++) {
      expect(GLOSSARY[i]!.term).toBe(sorted[i]!.term);
    }
  });
});


// P.64.A — copy-honesty regression guard. The Learn content had drifted
// (claimed "7 strategies", omitted the conviction gate, under-counted the
// roster). Pin the corrected, conviction-framed reality so it can't silently
// regress.
describe("learn_content copy honesty (P.64.A)", () => {
  const blob = JSON.stringify(LEARN_SECTIONS);

  it("reflects the conviction-gated reality (P.76 start-unlocked / lock-losers)", () => {
    expect(blob).toContain("UNLOCKED");
    expect(blob).toContain("PROVEN");
    expect(blob).toContain("LOCKED");
    expect(blob).toContain("ConvictionGate");
  });

  it("no longer carries the stale strategy-count / retired-strategy claims", () => {
    expect(blob).not.toContain("up to 7 strategies");
    expect(blob).not.toContain("8-strategy book grid");
    expect(blob).not.toContain("the other 4 quant strategies");
  });
});


// P.91 Batch 6 — the LIVE lock changed shape: there is no `--confirm-live`
// CLI flag and no intraday-margin gate any more, five gates are what
// CONNECT needs, and every gate is re-checked on each real-money order.
// P.100 P0.5 — a SEVENTH gate (the engine's in-memory kill state) is
// order-time only, so the connect count is unchanged.
// The Learn copy is where an operator goes to understand that, so pin it.
describe("learn_content LIVE-lock copy truth (P.91)", () => {
  const blob = JSON.stringify(LEARN_SECTIONS);

  it("describes the current gates", () => {
    expect(blob).toContain("LIVE trading enabled");
    expect(blob).toContain("LIVE credential slot");
    expect(blob).toContain("armed for today");
    expect(blob).toContain("quiz");
    expect(blob).toContain("kill flag");
    expect(blob).toContain("kill switch not engaged");
  });

  it("says five gates connect and all seven are re-checked per order", () => {
    expect(blob).toContain("CONNECT");
    expect(blob).toContain("EVERY real-money order");
    expect(blob).toContain("fails CLOSED");
  });

  it("no longer claims a CLI flag or a margin gate is part of the lock", () => {
    expect(blob).not.toContain("--confirm-live");
    // the flag files moved out of the process-CWD `data/` directory
    expect(blob).not.toContain("data/live_trading_unlocked.flag");
  });

  it("does not claim PDT is eliminated — the bot enforces it (P.91 Batch 3)", () => {
    expect(blob).not.toContain("eliminated June 2026");
    expect(blob).toContain("3 day trades per 5 rolling business days");
  });
});
