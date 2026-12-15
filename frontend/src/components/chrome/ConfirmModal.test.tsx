/**
 * P.41.L — ConfirmModal viewport-clamped width.
 *
 * Regression context: previously the modal was fixed at `minWidth:
 * 360px` with no `maxWidth`, overflowing on phone viewports (< 400px
 * wide). Now `min(360px, calc(100vw - 32px))` + `max-width:
 * calc(100vw - 32px)` keeps it inside the viewport with a 16px gutter
 * on each side.
 */
import { describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { ConfirmModal } from "./ConfirmModal";

/** The Enter path arms on the next macrotask (P.91 review B2-01). */
async function armTick() {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });
}

describe("ConfirmModal", () => {
  it("does not render when closed", () => {
    const { container } = render(
      <ConfirmModal
        open={false}
        title="Confirm"
        body="Are you sure?"
        onConfirm={() => {}}
        onCancel={() => {}}
      />,
    );
    expect(container.firstChild).toBeNull();
  });

  it("renders title + body when open", () => {
    render(
      <ConfirmModal
        open
        title="Confirm Action"
        body="Do you want to proceed?"
        onConfirm={() => {}}
        onCancel={() => {}}
      />,
    );
    expect(screen.getByText("Confirm Action")).toBeInTheDocument();
    expect(screen.getByText("Do you want to proceed?")).toBeInTheDocument();
    // P.66 a11y — the dialog has an accessible name via aria-labelledby → title.
    const dialog = screen.getByRole("dialog");
    const labelledby = dialog.getAttribute("aria-labelledby");
    expect(labelledby).toBeTruthy();
    expect(document.getElementById(labelledby!)?.textContent).toBe(
      "Confirm Action",
    );
  });

  it("clamps minWidth + maxWidth to the viewport (P.41.L)", () => {
    render(
      <ConfirmModal
        open
        title="Confirm"
        body="Body text"
        onConfirm={() => {}}
        onCancel={() => {}}
      />,
    );
    // The inner card is the dialog's first child after the overlay.
    const dialog = screen.getByRole("dialog");
    const card = dialog.querySelector("div") as HTMLElement;
    expect(card).not.toBeNull();
    // Both bounds reference 100vw so the modal can shrink on phones.
    expect(card.style.minWidth).toContain("100vw");
    expect(card.style.maxWidth).toContain("100vw");
  });

  // ─────────────── P.91 — requireTypedText (typed-confirm gate) ───────────────

  it("P.91 — with requireTypedText the confirm button + Enter are inert until the exact phrase is typed", async () => {
    const onConfirm = vi.fn();
    render(
      <ConfirmModal
        open
        title="Connect LIVE?"
        body="Real money."
        requireTypedText="LIVE"
        onConfirm={onConfirm}
        onCancel={() => {}}
      />,
    );
    const input = screen.getByTestId("confirm-typed-input") as HTMLInputElement;
    const btn = screen.getByTestId("confirm-modal-confirm");
    expect(btn).toBeDisabled();
    // Enter with nothing typed → nothing.
    fireEvent.keyDown(window, { key: "Enter" });
    expect(onConfirm).not.toHaveBeenCalled();
    // Click while disabled → nothing.
    fireEvent.click(btn);
    expect(onConfirm).not.toHaveBeenCalled();
    // Wrong case → still disabled.
    fireEvent.change(input, { target: { value: "live" } });
    expect(btn).toBeDisabled();
    fireEvent.keyDown(window, { key: "Enter" });
    expect(onConfirm).not.toHaveBeenCalled();
    // Exact phrase → enabled; Enter now confirms.
    fireEvent.change(input, { target: { value: "LIVE" } });
    await waitFor(() => expect(btn).not.toBeDisabled());
    await armTick();
    fireEvent.keyDown(window, { key: "Enter" });
    expect(onConfirm).toHaveBeenCalledTimes(1);
    fireEvent.click(btn);
    expect(onConfirm).toHaveBeenCalledTimes(2);
  });

  it("P.91 — without requireTypedText the modal behaves as before (no input, Enter confirms)", async () => {
    const onConfirm = vi.fn();
    render(
      <ConfirmModal open title="Pause?" body="x" onConfirm={onConfirm} onCancel={() => {}} />,
    );
    expect(screen.queryByTestId("confirm-typed-input")).toBeNull();
    expect(screen.getByTestId("confirm-modal-confirm")).not.toBeDisabled();
    await armTick();
    fireEvent.keyDown(window, { key: "Enter" });
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it("P.91 review B2-01 — the keydown that OPENED the modal can never be the one that confirms", () => {
    const onConfirm = vi.fn();
    render(
      <ConfirmModal open title="Pause?" body="x" onConfirm={onConfirm} onCancel={() => {}} />,
    );
    // Same tick as the open render: the in-flight keydown reaches window
    // before the arm timer fires → must be ignored even with no typed gate.
    fireEvent.keyDown(window, { key: "Enter" });
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("P.91 review B2-01 — a phrase typed in a previous session is cleared on CLOSE (first reopen render is inert)", async () => {
    const onConfirm = vi.fn();
    const props = { title: "t", body: "b", requireTypedText: "LIVE", onConfirm, onCancel: () => {} };
    const { rerender } = render(<ConfirmModal open {...props} />);
    fireEvent.change(screen.getByTestId("confirm-typed-input"), { target: { value: "LIVE" } });
    await waitFor(() => expect(screen.getByTestId("confirm-modal-confirm")).not.toBeDisabled());
    // Cancel (close) without confirming — the modal stays mounted.
    rerender(<ConfirmModal open={false} {...props} />);
    // Reopen: even after the arm tick, nothing typed → Enter must be inert
    // and the confirm button disabled on the very first paint.
    rerender(<ConfirmModal open {...props} />);
    expect(screen.getByTestId("confirm-modal-confirm")).toBeDisabled();
    await armTick();
    fireEvent.keyDown(window, { key: "Enter" });
    expect(onConfirm).not.toHaveBeenCalled();
    expect((screen.getByTestId("confirm-typed-input") as HTMLInputElement).value).toBe("");
  });

  it("P.91 review B2-02/07 — Enter while a BUTTON (Cancel) has focus does not fire onConfirm", async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(
      <ConfirmModal open title="Pause?" body="x" onConfirm={onConfirm} onCancel={onCancel} />,
    );
    await armTick();
    const cancel = screen.getByRole("button", { name: "Cancel" });
    cancel.focus();
    // Native activation owns Enter on a focused button; the window handler
    // must stand down so onConfirm cannot run ahead of the Cancel click.
    fireEvent.keyDown(cancel, { key: "Enter" });
    expect(onConfirm).not.toHaveBeenCalled();
    // …and Enter from the body (no button focused) still confirms.
    fireEvent.keyDown(window, { key: "Enter" });
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it("P.91 — the typed phrase resets when the modal reopens", async () => {
    const { rerender } = render(
      <ConfirmModal open title="t" body="b" requireTypedText="LIVE" onConfirm={() => {}} onCancel={() => {}} />,
    );
    fireEvent.change(screen.getByTestId("confirm-typed-input"), { target: { value: "LIVE" } });
    await waitFor(() => expect(screen.getByTestId("confirm-modal-confirm")).not.toBeDisabled());
    rerender(
      <ConfirmModal open={false} title="t" body="b" requireTypedText="LIVE" onConfirm={() => {}} onCancel={() => {}} />,
    );
    rerender(
      <ConfirmModal open title="t" body="b" requireTypedText="LIVE" onConfirm={() => {}} onCancel={() => {}} />,
    );
    expect((screen.getByTestId("confirm-typed-input") as HTMLInputElement).value).toBe("");
    expect(screen.getByTestId("confirm-modal-confirm")).toBeDisabled();
  });
});

describe("ConfirmModal focus (P.105 review)", () => {
  it("does not pull focus back to Confirm when the parent re-renders", async () => {
    // The focus call used to live in the keydown effect, whose deps include
    // onConfirm/onCancel. Every caller passes inline arrows, so any parent
    // re-render re-ran it. On the Go LIVE panel — which polls every 15s —
    // that silently moved the operator's focus onto a DESTRUCTIVE confirm
    // while they were still reading it, where a stray Enter activates it.
    function Harness({ tick }: { tick: number }) {
      return (
        <ConfirmModal
          open
          destructive
          title="Start the engine?"
          body={<span>tick {tick}</span>}
          confirmLabel="Start engine"
          onConfirm={() => {}}
          onCancel={() => {}}
        />
      );
    }
    const { rerender } = render(<Harness tick={0} />);
    await armTick();
    const confirm = screen.getByTestId("confirm-modal-confirm");
    expect(document.activeElement).toBe(confirm);

    // The operator moves focus away (e.g. onto Cancel to back out).
    const cancel = screen.getByText("Cancel");
    (cancel as HTMLElement).focus();
    expect(document.activeElement).toBe(cancel);

    // A poll lands: same modal, new inline callback identities.
    rerender(<Harness tick={1} />);
    await armTick();
    expect(document.activeElement).toBe(cancel);
  });
});
