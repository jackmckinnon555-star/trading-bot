/**
 * P.101 review 6 — only a flatten VERDICT ("not confirmed") may keep a later
 * "a flatten is still running" answer off the screen. A "the kill request
 * failed" error can be wrong (a proxy timed out while the flatten kept
 * running), so an in_progress answer must replace it.
 *
 * killResult.ts keeps module-level state (which kind of kill-press toast is
 * showing), so every test imports fresh copies of it and the toast store.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

const post = vi.fn();

vi.mock("./api", () => ({
  api: {
    post: (...a: unknown[]) => post(...a),
    get: vi.fn(),
  },
}));

type ToastMod = typeof import("./toast");
type KillMod = typeof import("./killResult");

let toast: ToastMod["toast"];
let postKill: KillMod["postKill"];
let reportKillResult: KillMod["reportKillResult"];

const RUNNING_NOTE =
  "The kill is engaged and the engine is paused, but a flatten started by an earlier KILL press is still running — its result will follow";

function killPressToasts() {
  return toast._peek().filter((t) => t.key === "kill-press");
}

describe("kill-press toast after review 6", () => {
  beforeEach(async () => {
    post.mockReset();
    vi.resetModules();
    ({ toast } = await import("./toast"));
    ({ postKill, reportKillResult } = await import("./killResult"));
    toast._reset();
  });

  it("an in_progress answer replaces a 'kill request failed' error (review 6 confirmed#8)", async () => {
    post.mockRejectedValueOnce(new Error("API 504 Gateway Timeout"));
    post.mockResolvedValueOnce({ killed: true, complete: false, in_progress: true, note: RUNNING_NOTE });

    expect(await postKill()).toBeNull();
    const failed = killPressToasts();
    expect(failed).toHaveLength(1);
    expect(failed[0]?.tone).toBe("error");
    expect(failed[0]?.message).toMatch(/The kill request failed/);

    await postKill();
    const q = killPressToasts();
    expect(q).toHaveLength(1);
    expect(toast._peek()).toHaveLength(1);
    expect(q[0]?.tone).toBe("warn");
    expect(q[0]?.message).toBe(RUNNING_NOTE);
    expect(q[0]?.persist).toBe(false);
  });

  it("a 'not confirmed' verdict error is still not replaced by an in_progress answer (review 6 confirmed#8 control)", async () => {
    post.mockResolvedValueOnce({ killed: true, complete: false, note: "1 unconfirmed" });
    post.mockResolvedValueOnce({ killed: true, complete: false, in_progress: true, note: RUNNING_NOTE });

    await postKill();
    await postKill();

    expect(post).toHaveBeenCalledTimes(2);
    const q = killPressToasts();
    expect(q).toHaveLength(1);
    expect(q[0]?.tone).toBe("error");
    expect(q[0]?.message).toBe("1 unconfirmed");
    expect(q[0]?.persist).toBe(true);
  });

  it("a request failure that replaced a verdict no longer blocks the in_progress answer (review 6 confirmed#8)", async () => {
    post.mockResolvedValueOnce({ killed: true, complete: false, note: "1 unconfirmed" });
    post.mockRejectedValueOnce(new Error("Failed to fetch"));
    post.mockResolvedValueOnce({ killed: true, complete: false, in_progress: true, note: RUNNING_NOTE });

    await postKill();
    await postKill();
    expect(killPressToasts()[0]?.message).toMatch(/The kill request failed/);

    await postKill();
    const q = killPressToasts();
    expect(q).toHaveLength(1);
    expect(q[0]?.tone).toBe("warn");
    expect(q[0]?.message).toBe(RUNNING_NOTE);
  });

  // killResult.ts only suppresses the warning while the verdict toast is
  // still SHOWING. pressToastKind stays "verdict" after that toast leaves
  // the screen, so each case below sets the verdict up itself (modules are
  // reset per test) and then removes the toast without a new kill press.
  it.each([
    ["dismissed with its close-X", (id: number) => toast.dismiss(id)],
    ["cleared with every other toast", () => toast.dismissAll()],
    [
      "evicted by five newer keyed alerts",
      () => {
        for (let i = 0; i < 5; i += 1) {
          toast.error(`breaker ${i}`, { persist: true, key: `breaker-${i}` });
        }
      },
    ],
  ])(
    "a verdict error that is no longer showing (%s) does not keep a later in_progress answer off the screen (review 6 uncovered: killResult.ts:46 conjunction)",
    async (_how, removeVerdict) => {
      post.mockResolvedValueOnce({ killed: true, complete: false, note: "1 unconfirmed" });
      post.mockResolvedValueOnce({ killed: true, complete: false, in_progress: true, note: RUNNING_NOTE });

      await postKill();
      const verdict = killPressToasts();
      expect(verdict).toHaveLength(1);
      expect(verdict[0]?.tone).toBe("error");
      expect(verdict[0]?.message).toBe("1 unconfirmed");

      removeVerdict(verdict[0]!.id);
      expect(killPressToasts()).toHaveLength(0);

      await postKill();
      expect(post).toHaveBeenCalledTimes(2);
      const q = killPressToasts();
      expect(q).toHaveLength(1);
      expect(q[0]?.tone).toBe("warn");
      expect(q[0]?.message).toBe(RUNNING_NOTE);
      expect(q[0]?.persist).toBe(false);
    },
  );

  it("a verdict that follows a request failure blocks the in_progress answer again (review 6 confirmed#8)", async () => {
    post.mockRejectedValueOnce(new Error("Failed to fetch"));
    post.mockResolvedValueOnce({ killed: true, complete: false, note: "1 unconfirmed" });

    await postKill();
    await postKill();
    reportKillResult({ killed: true, complete: false, in_progress: true, note: RUNNING_NOTE });

    const q = killPressToasts();
    expect(q).toHaveLength(1);
    expect(q[0]?.tone).toBe("error");
    expect(q[0]?.message).toBe("1 unconfirmed");
  });

  // killResult.ts:46 returns early when a showing verdict suppresses an
  // in_progress answer. That early return must leave the recorded kind at
  // "verdict": if it reset or overwrote the kind, the NEXT in_progress
  // answer (a re-press from the K hotkey, a second tab, or after a timeout)
  // would replace the persistent 'not confirmed' error with an 8-second
  // warning while the unconfirmed flatten still applies.
  it("a suppressed in_progress answer does not use up the verdict: a second in_progress answer is suppressed too (review 8 frontend-unpinned: review 6 killResult.ts:46)", async () => {
    post.mockResolvedValueOnce({ killed: true, complete: false, note: "1 unconfirmed" });
    post.mockResolvedValueOnce({ killed: true, complete: false, in_progress: true, note: RUNNING_NOTE });
    post.mockResolvedValueOnce({ killed: true, complete: false, in_progress: true, note: RUNNING_NOTE });

    const expectVerdictShowing = () => {
      const q = killPressToasts();
      expect(q).toHaveLength(1);
      expect(toast._peek()).toHaveLength(1);
      expect(q[0]?.tone).toBe("error");
      expect(q[0]?.message).toBe("1 unconfirmed");
      expect(q[0]?.persist).toBe(true);
      return q[0]!.id;
    };

    await postKill();
    const verdictId = expectVerdictShowing();

    // First re-press: suppressed under the showing verdict.
    await postKill();
    expect(expectVerdictShowing()).toBe(verdictId);

    // Second re-press: still suppressed, the same verdict toast stays.
    await postKill();
    expect(post).toHaveBeenCalledTimes(3);
    expect(expectVerdictShowing()).toBe(verdictId);
  });

  // The tone check at killResult.ts:46 and the complete:true branch's
  // `pressToastKind = "info"` (:66) each make the other redundant for this
  // sequence, so neither alone is pinned; this pins the pair together. A
  // 'Flatten confirmed' success replaced the verdict, so a later
  // in_progress answer must show.
  it("after a clean result replaced the verdict, a later in_progress answer shows its warning (review 8 frontend-unpinned: review 6 killResult.ts:46 with :66)", async () => {
    post.mockResolvedValueOnce({ killed: true, complete: false, note: "1 unconfirmed" });
    post.mockResolvedValueOnce({ killed: true, complete: true, note: null });
    post.mockResolvedValueOnce({ killed: true, complete: false, in_progress: true, note: RUNNING_NOTE });

    await postKill();
    expect(killPressToasts()[0]?.tone).toBe("error");

    await postKill();
    const clean = killPressToasts();
    expect(clean).toHaveLength(1);
    expect(toast._peek()).toHaveLength(1);
    expect(clean[0]?.tone).toBe("success");
    expect(clean[0]?.message).toMatch(/^Flatten confirmed/);

    await postKill();
    expect(post).toHaveBeenCalledTimes(3);
    const q = killPressToasts();
    expect(q).toHaveLength(1);
    expect(toast._peek()).toHaveLength(1);
    expect(q[0]?.tone).toBe("warn");
    expect(q[0]?.message).toBe(RUNNING_NOTE);
    expect(q[0]?.persist).toBe(false);
  });
});
