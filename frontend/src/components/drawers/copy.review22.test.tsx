/**
 * P.103 round 22 — gate counts the round-21 copy fix missed.
 *
 * - The Help drawer's LIVE mode row still said "Six checks … ALL SIX"
 *   (the Safety row was fixed to seven in round 21).
 * - The command palette's Go LIVE and Switch-to-LIVE entries still said
 *   "the six gates" / "all six on every order".
 *
 * Every test fails on the round-21 components.
 */
import { describe, expect, it } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

import { HelpDrawer } from "./HelpDrawer";
import { buildCommands, type BuildCommandsCtx } from "../../lib/commands";

describe("HelpDrawer — the LIVE mode row", () => {
  it("names seven checks, five to connect and all seven on every order", () => {
    render(<HelpDrawer open={true} onClose={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /how modes work/i }));
    const live = screen.getByText(/Requires your own LIVE Alpaca keys/).textContent ?? "";
    expect(live).toMatch(/Seven checks guard it/);
    expect(live).toMatch(/the engine's kill switch not engaged/);
    expect(live).toMatch(/ALL SEVEN are re-checked/);
    expect(live).not.toMatch(/Six checks|ALL SIX/);
  });
});

describe("command palette — the LIVE entries", () => {
  const ctx = new Proxy({}, { get: () => () => {} }) as unknown as BuildCommandsCtx;
  const cmds = buildCommands(ctx);

  it("Go LIVE names seven gates", () => {
    const c = cmds.find((x) => x.id === "ov.live-readiness");
    expect(c?.subtitle).toMatch(/seven gates/);
    expect(c?.subtitle).not.toMatch(/six/);
  });

  it("Switch to LIVE: five gates to connect, all seven on every order", () => {
    const c = cmds.find((x) => x.id === "mode.live");
    expect(c?.subtitle).toMatch(/five gates to connect, all seven on every order/);
  });
});
