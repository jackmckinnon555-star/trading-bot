/**
 * ConfirmModal — confirmation dialog used for destructive actions
 * (KILL switch, force-apply optimizer, manual override of a live trade).
 *
 * P.91 — `requireTypedText`: when set, the operator must TYPE the exact
 * phrase before the confirm button (and the Enter key) will act. Used for
 * the DEMO/PAPER→LIVE switch ("LIVE") and the real-money enable toggle
 * ("ENABLE LIVE") so a slip of the mouse or a stray Enter can never route
 * real money.
 */
import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import { useFocusTrap } from "../../lib/hooks/useFocusTrap";

export interface ConfirmModalProps {
  open: boolean;
  title: string;
  body: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  destructive?: boolean;
  /**
   * P.91 — exact phrase the operator must type before confirming.
   * Confirm stays disabled (and Enter is inert) until the input matches.
   */
  requireTypedText?: string;
  onConfirm: () => void;
  onCancel: () => void;
}

export function ConfirmModal({
  open,
  title,
  body,
  confirmLabel = "Confirm",
  cancelLabel = "Cancel",
  destructive = false,
  requireTypedText,
  onConfirm,
  onCancel,
}: ConfirmModalProps) {
  const ref = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  // P.66 — give the dialog an accessible name (WCAG): link role="dialog"
  // to its visible title via aria-labelledby.
  const titleId = useId();
  const typedId = useId();
  const [typed, setTyped] = useState("");

  const needsTyped = Boolean(requireTypedText);
  const typedOk = !needsTyped || typed === requireTypedText;

  // P.64.B — trap Tab within the modal + restore focus to the trigger on close.
  useFocusTrap(panelRef, open);

  // Reset the typed phrase on EVERY open/close transition. The modal is
  // permanently mounted by its callers (ModeSwitcher, AppFrame), so
  // resetting only on open would let a phrase typed in a previous session
  // (confirmed OR cancelled) survive in state — and the very first render
  // of the next open would compute `typedOk === true` from it (P.91 review
  // finding B2-01).
  useEffect(() => {
    setTyped("");
  }, [open]);

  useEffect(() => {
    if (!open) return;
    // P.91 review B2-01 — the keydown that OPENED the modal (e.g. Enter on
    // a command-palette row) is still propagating to `window` when this
    // effect registers its listener (React flushes the sync-lane render in
    // a microtask between the palette's handler and the window phase). Arm
    // the Enter path on the next macrotask so an in-flight keydown can
    // never be the one that confirms.
    let armed = false;
    const armTimer = window.setTimeout(() => {
      armed = true;
    }, 0);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onCancel();
        return;
      }
      if (e.key !== "Enter") return;
      if (!armed) return;
      // P.91 review B2-02/07 — when a BUTTON has focus, native activation
      // owns Enter (Cancel → onCancel, Confirm → its own typedOk-gated
      // onClick). Firing onConfirm here as well would run the confirm
      // BEFORE the focused Cancel's click lands.
      const target = e.target as HTMLElement | null;
      if (target && target.tagName === "BUTTON") return;
      // P.91 — Enter honors the typed-confirm gate: it never fires the
      // confirm while the phrase doesn't match.
      if (typedOk) onConfirm();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.clearTimeout(armTimer);
      window.removeEventListener("keydown", onKey);
    };
  }, [open, onCancel, onConfirm, typedOk, needsTyped]);

  // P.105 review — focus belongs to the OPEN transition, not to this
  // component's every re-render. It used to sit in the effect above, whose
  // deps include `onConfirm`/`onCancel` — and every caller passes inline
  // arrows, so any parent re-render re-ran it and pulled focus back onto
  // the Confirm button. On a panel that polls (the Go LIVE readiness
  // checklist refreshes every 15 s) that silently moved the operator's
  // focus onto a DESTRUCTIVE confirm while they were still reading it,
  // where a stray Enter or Space activates it.
  useEffect(() => {
    if (!open) return;
    if (needsTyped) inputRef.current?.focus();
    else ref.current?.focus();
  }, [open, needsTyped]);

  if (!open) return null;

  return (
    <div
      role="dialog"
      aria-modal
      aria-labelledby={titleId}
      onClick={onCancel}
      style={{
        position: "fixed",
        inset: 0,
        background: "rgba(0,0,0,0.6)",
        display: "grid",
        placeItems: "center",
        zIndex: "var(--z-modal)" as unknown as number,
      }}
    >
      <div
        ref={panelRef}
        onClick={(e) => e.stopPropagation()}
        style={{
          // P.41.L — viewport-clamped width. Previously the modal was
          // fixed at minWidth: 360 with no upper bound, overflowing on
          // phone viewports (< 400px). Now it shrinks gracefully while
          // honouring a 16px gutter on each side.
          minWidth: "min(360px, calc(100vw - 32px))",
          maxWidth: "calc(100vw - 32px)",
          padding: "var(--sp-5)",
          background: "var(--bg-panel)",
          border: `1px solid ${destructive ? "var(--neg)" : "var(--border-default)"}`,
          borderRadius: "var(--r-md)",
          boxShadow: "var(--shadow-overlay)",
        }}
      >
        <div
          id={titleId}
          style={{
            fontSize: "var(--fs-md)",
            fontWeight: 700,
            color: destructive ? "var(--neg-strong)" : "var(--text-primary)",
            letterSpacing: "0.06em",
            textTransform: "uppercase",
            marginBottom: "var(--sp-3)",
          }}
        >
          {title}
        </div>
        <div style={{ color: "var(--text-secondary)", fontSize: "var(--fs-sm)", marginBottom: "var(--sp-4)" }}>
          {body}
        </div>
        {needsTyped ? (
          <div style={{ marginBottom: "var(--sp-4)" }}>
            <label
              htmlFor={typedId}
              style={{
                display: "block",
                fontSize: "var(--fs-xs)",
                color: "var(--text-tertiary)",
                letterSpacing: "0.06em",
                textTransform: "uppercase",
                marginBottom: "var(--sp-1)",
              }}
            >
              Type <code style={{ color: "var(--text-primary)" }}>{requireTypedText}</code> to confirm
            </label>
            <input
              id={typedId}
              ref={inputRef}
              data-testid="confirm-typed-input"
              type="text"
              autoComplete="off"
              spellCheck={false}
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              aria-invalid={!typedOk}
              style={{
                width: "100%",
                boxSizing: "border-box",
                padding: "var(--sp-1) var(--sp-2)",
                background: "var(--bg-panel-elevated)",
                border: `1px solid ${typedOk ? "var(--pos)" : "var(--border-default)"}`,
                borderRadius: "var(--r-sm)",
                color: "var(--text-primary)",
                fontFamily: "var(--font-mono)",
                fontSize: "var(--fs-sm)",
              }}
            />
          </div>
        ) : null}
        <div style={{ display: "flex", gap: "var(--sp-2)", justifyContent: "flex-end" }}>
          <button
            type="button"
            onClick={onCancel}
            style={{
              padding: "var(--sp-1) var(--sp-3)",
              background: "var(--bg-panel-elevated)",
              border: "1px solid var(--border-default)",
              color: "var(--text-secondary)",
              fontSize: "var(--fs-xs)",
              letterSpacing: "0.06em",
              borderRadius: "var(--r-sm)",
            }}
          >
            {cancelLabel}
          </button>
          <button
            ref={ref}
            type="button"
            onClick={() => {
              if (typedOk) onConfirm();
            }}
            disabled={!typedOk}
            aria-disabled={!typedOk}
            data-testid="confirm-modal-confirm"
            style={{
              padding: "var(--sp-1) var(--sp-3)",
              background: destructive ? "var(--neg)" : "var(--cyan)",
              color: destructive ? "white" : "var(--bg-base)",
              fontWeight: 700,
              fontSize: "var(--fs-xs)",
              letterSpacing: "0.06em",
              borderRadius: "var(--r-sm)",
            }}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
