import { describe, expect, it } from "vitest";
import { entryMarkerKind } from "./TradeChart";
import { buildCommands } from "../../lib/commands";

describe("P.101 C4 — entry markers follow the trade side", () => {
  it("a short entry is a SELL marker, not a BUY", () => {
    expect(entryMarkerKind("SELL")).toBe("SELL");
    expect(entryMarkerKind("sell")).toBe("SELL");
    expect(entryMarkerKind("BUY")).toBe("BUY");
    expect(entryMarkerKind(null)).toBe("BUY");
  });
});

describe("P.101 C6 — no command posts to a pretend optimizer", () => {
  it("the palette has no optimizer commands", () => {
    const noop = () => {};
    const cmds = buildCommands({
      navigate: noop, triggerKill: noop, triggerPause: noop, triggerResume: noop,
      openExport: noop, openHotkeyHelp: noop, openSettings: noop,
      openDrawer: noop, switchMode: noop,
    } as unknown as Parameters<typeof buildCommands>[0]);
    expect(cmds.some((c) => c.id.startsWith("opt."))).toBe(false);
  });
});
