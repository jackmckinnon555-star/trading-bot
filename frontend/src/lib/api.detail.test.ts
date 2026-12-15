/**
 * P.91 — `detailToString` flattens FastAPI `detail` payloads so a structured
 * refusal (`{error, blockers:[...]}` from POST /api/mode/live, `{error, msg}`
 * from /live-readiness) never renders as "[object Object]".
 */
import { describe, expect, it } from "vitest";

import { detailToString } from "./api";

describe("detailToString", () => {
  it("passes strings through and falls back when empty", () => {
    expect(detailToString("nope")).toBe("nope");
    expect(detailToString("", "fallback")).toBe("fallback");
    expect(detailToString(undefined, "fb")).toBe("fb");
    expect(detailToString(null, "fb")).toBe("fb");
  });

  it("joins blockers with the error head", () => {
    expect(
      detailToString({
        error: "live_unlocked_failed",
        blockers: ["LIVE account key saved + verified", "Armed for today"],
      }),
      // P.96 B3 — deliberate update: the machine code is masked into
      // operator language now. A DIFFERENT error code still renders raw
      // (pinned below), so only the LIVE-lock shape changed.
    ).toBe("LIVE is locked: LIVE account key saved + verified · Armed for today");
  });

  it("prefers msg / message / error for object details", () => {
    expect(detailToString({ error: "typed_confirm_required", msg: "Type ENABLE LIVE" })).toBe(
      "Type ENABLE LIVE",
    );
    expect(detailToString({ message: "hi" })).toBe("hi");
    expect(detailToString({ error: "boom" })).toBe("boom");
  });

  it("renders pydantic 422 arrays readably", () => {
    expect(
      detailToString([
        { loc: ["body", "enabled"], msg: "field required", type: "missing" },
        { loc: ["body", "typed"], msg: "str type expected", type: "type" },
      ]),
    ).toBe("enabled: field required; typed: str type expected");
  });

  it("never yields [object Object]", () => {
    expect(detailToString({ weird: { nested: 1 } })).not.toContain("[object Object]");
    expect(detailToString([{ a: 1 }])).not.toContain("[object Object]");
  });

  it("keeps the raw head for non-LIVE error codes (behaviour preserved)", () => {
    expect(
      detailToString({ error: "some_other_code", blockers: ["X", "Y"] }),
    ).toBe("some_other_code: X · Y");
  });

  it("appends the first failing gate's hint when details are present (P.96)", () => {
    expect(
      detailToString({
        error: "live_unlocked_failed",
        blockers: ["Live account usable (ACTIVE, not blocked)"],
        details: [
          { label: "Live account usable", detail: "stale probe", hint: "press 'Test connection' on the LIVE key" },
        ],
      }),
    ).toBe(
      "LIVE is locked: Live account usable (ACTIVE, not blocked) — press 'Test connection' on the LIVE key",
    );
  });

  it("ignores empty / malformed details without changing the output (P.96)", () => {
    const base = "LIVE is locked: A · B";
    expect(
      detailToString({ error: "live_unlocked_failed", blockers: ["A", "B"], details: [] }),
    ).toBe(base);
    expect(
      detailToString({ error: "live_unlocked_failed", blockers: ["A", "B"], details: "junk" }),
    ).toBe(base);
    expect(
      detailToString({ error: "live_unlocked_failed", blockers: ["A", "B"], details: [{ label: "x" }] }),
    ).toBe(base);
    // never [object Object] through the new shape either
    expect(
      detailToString({ error: "live_unlocked_failed", blockers: ["A"], details: [{ hint: "" }] }),
    ).not.toContain("[object Object]");
  });

});
