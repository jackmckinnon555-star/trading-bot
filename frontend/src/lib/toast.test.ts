import { beforeEach, describe, expect, it } from "vitest";
import { toast } from "./toast";

describe("toast queue", () => {
  beforeEach(() => toast._reset());

  it("replaces a showing toast that has the same key", () => {
    toast.error("engaging", { persist: true, key: "kill:X" });
    toast.info("unrelated");
    toast.warn("finished", { key: "kill:X" });
    const q = toast._peek();
    // P.101 review 5 (deliberate update) — the replacement is the newest.
    expect(q.map((t) => t.message)).toEqual(["unrelated", "finished"]);
    expect(q[1]?.persist).toBe(false);
  });

  it("does not evict a toast that just replaced an older one", () => {
    toast.error("positions are being closed", { persist: true, key: "kill:X" });
    for (let i = 1; i <= 4; i += 1) toast.info(`info-${i}`);
    toast.warn("flatten finished", { key: "kill:X" });
    toast.info("one more");
    const q = toast._peek().map((t) => t.message);
    expect(q).toContain("flatten finished");
    expect(q).not.toContain("info-1");
  });

  it("drops the oldest non-persistent toast before a persistent one", () => {
    toast.error("sticky kill", { persist: true });
    for (let i = 1; i <= 5; i += 1) toast.info(`info-${i}`);
    const q = toast._peek();
    expect(q).toHaveLength(5);
    expect(q[0]?.message).toBe("sticky kill");
    expect(q.map((t) => t.message)).not.toContain("info-1");
  });

  it("shows a routine toast pushed while every other toast is persistent", () => {
    for (let i = 1; i <= 5; i += 1) toast.error(`p-${i}`, { persist: true });
    toast.warn("breaker KILL_24H");
    const q = toast._peek().map((t) => t.message);
    expect(q).toContain("breaker KILL_24H");
    expect(q).not.toContain("p-1");
    expect(q).toHaveLength(5);
  });

  it("keeps a keyed kill toast over unkeyed persistent ones", () => {
    toast.error("kill NOT confirmed", { persist: true, key: "kill:DAILY_LOSS_5PCT" });
    for (let i = 1; i <= 4; i += 1) toast.error(`press-${i}`, { persist: true });
    toast.info("routine");
    const q = toast._peek().map((t) => t.message);
    expect(q).toContain("kill NOT confirmed");
    expect(q).toContain("routine");
    expect(q).not.toContain("press-1");
  });

  it("drops the oldest when every toast is persistent", () => {
    for (let i = 1; i <= 6; i += 1) toast.error(`p-${i}`, { persist: true });
    expect(toast._peek().map((t) => t.message)).toEqual(["p-2", "p-3", "p-4", "p-5", "p-6"]);
  });
});
