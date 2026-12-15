/**
 * P.103 round 22 — the KILL wording (dialog + Help drawer) must not promise
 * that manual orders are always left alone: when a close is refused, or one
 * of this app's stop or target orders cannot be cancelled, the kill cancels
 * every other open order on that symbol, a manual one included
 * (kill_switch._free_symbol_orders). Fails on the round-21 wording.
 */
import { describe, expect, it } from "vitest";

import { KILL_CONFIRM_BODY, KILL_HELP_BODY, KILL_SCOPE } from "./killCopy";

describe("KILL copy — when a manual order can be cancelled", () => {
  it("states the refused-close exception instead of 'left alone'", () => {
    for (const s of [KILL_SCOPE, KILL_CONFIRM_BODY, KILL_HELP_BODY]) {
      expect(s).not.toMatch(/left alone/);
      expect(s).toMatch(/close is refused/);
      expect(s).toMatch(/a manual one included/);
      expect(s).toMatch(/this app placed/);
      // P.103 round 23 (tests#10) — the second trigger is pinned too.
      expect(s).toMatch(/stop or target orders can't be cancelled/);
    }
  });
});
