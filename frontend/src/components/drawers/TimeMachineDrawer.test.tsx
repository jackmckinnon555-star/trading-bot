/**
 * P.72.R — TimeMachineDrawer resets to the collapsed ~1h-ago default
 * SYNCHRONOUSLY on reopen (adjust-state-during-render), so the snapshot
 * query never commits with the previous session's stale tsMs.
 *
 * The drawer stays MOUNTED (only `open` toggles); before the fix the
 * reset lived in a `[open]` effect that ran a commit late — one wasted
 * fetch for the stale timestamp + a flash of the prior snapshot.
 */
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

vi.mock("../../lib/hooks/useTimeMachine", () => ({
  useTimeMachineSnapshot: vi.fn(() => ({ data: undefined })),
  useTimeMachineDiff: vi.fn(() => ({ data: undefined })),
}));

import { TimeMachineDrawer } from "./TimeMachineDrawer";

describe("TimeMachineDrawer (P.72.R reopen reset)", () => {
  it("resets the selected timestamp to ~1h ago on reopen", () => {
    const { rerender } = render(
      <TimeMachineDrawer open={true} onClose={() => {}} />,
    );
    // Default: 1.0h ago.
    expect(screen.getByText(/\(1\.0h ago\)/)).toBeInTheDocument();

    // Operator jumps to 7d ago.
    fireEvent.click(screen.getByRole("button", { name: /7d/ }));
    expect(screen.getByText(/\(168\.0h ago\)/)).toBeInTheDocument();

    // Close, then reopen — the FIRST committed render after reopen must
    // already show the reset default, not the stale 7d-ago selection.
    rerender(<TimeMachineDrawer open={false} onClose={() => {}} />);
    rerender(<TimeMachineDrawer open={true} onClose={() => {}} />);
    expect(screen.getByText(/\(1\.0h ago\)/)).toBeInTheDocument();
    expect(screen.queryByText(/\(168\.0h ago\)/)).not.toBeInTheDocument();
  });
});
