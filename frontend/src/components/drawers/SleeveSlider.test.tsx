/**
 * P.72.R — SleeveSlider re-syncs `local` ONLY when the SERVER value
 * actually changes.
 *
 * The P.72 version synced on `[value, busy]`, so the busy→false
 * transition at commit end (onCommit's refetch is not awaited) re-fired
 * the effect while `value` still held the OLD sleeve — a just-committed
 * slider snapped back to the stale value until the refetch landed, and a
 * background refetch returning an UNCHANGED value reset a mid-drag thumb.
 */
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("../../lib/api", () => ({
  api: { post: vi.fn().mockResolvedValue({}) },
}));

import { SleeveSlider } from "./StrategyLabDrawer";
import { api } from "../../lib/api";

function slider(): HTMLInputElement {
  return document.querySelector(
    'input[type="range"]',
  ) as HTMLInputElement;
}

describe("SleeveSlider (P.72.R server-value re-sync)", () => {
  it("does NOT snap back after a commit while the server value is unchanged", async () => {
    const onCommit = vi.fn();
    const { rerender } = render(
      <SleeveSlider
        strategyId="PAIRS_STAT_ARB"
        value={0.1}
        disabled={false}
        onCommit={onCommit}
      />,
    );
    expect(screen.getByText("10%")).toBeInTheDocument();

    // Drag to 25 and release → commit fires.
    fireEvent.change(slider(), { target: { value: "25" } });
    fireEvent.mouseUp(slider());
    await waitFor(() => expect(onCommit).toHaveBeenCalled());
    expect(api.post).toHaveBeenCalledWith(
      "/api/strategies/PAIRS_STAT_ARB/sleeve/lock",
      { sleeve_pct: 0.25 },
    );

    // The refetch has NOT landed yet: parent re-renders with the OLD
    // value. The P.72 busy→false sync snapped the thumb back to 10%.
    rerender(
      <SleeveSlider
        strategyId="PAIRS_STAT_ARB"
        value={0.1}
        disabled={false}
        onCommit={onCommit}
      />,
    );
    expect(screen.getByText("25%")).toBeInTheDocument();
  });

  it("still syncs when the server value genuinely changes", async () => {
    const { rerender } = render(
      <SleeveSlider
        strategyId="ORB_BREAKOUT"
        value={0.1}
        disabled={false}
        onCommit={() => {}}
      />,
    );
    expect(screen.getByText("10%")).toBeInTheDocument();

    // The refetch lands with a NEW server value → thumb syncs.
    rerender(
      <SleeveSlider
        strategyId="ORB_BREAKOUT"
        value={0.3}
        disabled={false}
        onCommit={() => {}}
      />,
    );
    await waitFor(() =>
      expect(screen.getByText("30%")).toBeInTheDocument(),
    );
  });

  it("reverts the thumb to the server value when the commit FAILS", async () => {
    // P.72.R review — the ref-guarded sync fires only on a server-value
    // CHANGE, and a failed POST never changes it, so the catch block must
    // reset `local` itself or the slider shows the uncommitted % forever.
    const alertSpy = vi.spyOn(window, "alert").mockImplementation(() => {});
    (api.post as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new Error("boom"),
    );
    render(
      <SleeveSlider
        strategyId="RSI2_REVERSION"
        value={0.2}
        disabled={false}
        onCommit={() => {}}
      />,
    );
    fireEvent.change(slider(), { target: { value: "60" } });
    fireEvent.mouseUp(slider());
    await waitFor(() => expect(alertSpy).toHaveBeenCalled());
    expect(screen.getByText("20%")).toBeInTheDocument();
    alertSpy.mockRestore();
  });

  it("commits a keyboard-only change on blur", async () => {
    // P.72.R review — arrow-key adjustments fire onChange but never
    // mouseup/touchend; leaving the control must commit the change.
    const onCommit = vi.fn();
    render(
      <SleeveSlider
        strategyId="DONCHIAN_SWING"
        value={0.1}
        disabled={false}
        onCommit={onCommit}
      />,
    );
    fireEvent.change(slider(), { target: { value: "40" } });
    fireEvent.blur(slider());
    await waitFor(() => expect(onCommit).toHaveBeenCalled());
    expect(api.post).toHaveBeenCalledWith(
      "/api/strategies/DONCHIAN_SWING/sleeve/lock",
      { sleeve_pct: 0.4 },
    );
  });

  it("an unchanged background refetch never resets a mid-drag thumb", () => {
    const { rerender } = render(
      <SleeveSlider
        strategyId="MOMENTUM_V2"
        value={0.1}
        disabled={false}
        onCommit={() => {}}
      />,
    );
    // Mid-drag (no mouseUp yet).
    fireEvent.change(slider(), { target: { value: "60" } });
    expect(screen.getByText("60%")).toBeInTheDocument();

    // 10s poll returns the same server value → must not reset the drag.
    rerender(
      <SleeveSlider
        strategyId="MOMENTUM_V2"
        value={0.1}
        disabled={false}
        onCommit={() => {}}
      />,
    );
    expect(screen.getByText("60%")).toBeInTheDocument();
  });
});
