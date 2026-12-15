import { describe, expect, it } from "vitest";

import { pushStateText } from "./SessionChecklistCard";

describe("pushStateText (P.101 review S1)", () => {
  it("never calls an undelivered push delivered", () => {
    expect(pushStateText("sent")).toBe("delivered");
    expect(pushStateText("no_channel")).toMatch(/not pushed/);
    expect(pushStateText("send_failed")).toMatch(/refused/);
    expect(pushStateText("send_unconfirmed")).toMatch(/not confirmed/);
    expect(pushStateText("sending")).toMatch(/interrupted/);
  });
});
