/**
 * EmptyHint — empty-state body with an inline kbd-action CTA.
 *
 * P.41.C N3 — consistent empty state across panels. Replaces ad-hoc
 * "<Empty>No data</Empty>" with a structured copy + clickable kbd
 * chip that fires the matching hotkey via `dispatchHotkey()`.
 *
 *   <EmptyHint
 *     summary="No open positions yet."
 *     ctaKey="L"
 *     ctaLabel="Enable a strategy"
 *     trailing="in DEMO to see virtual fills here within 30 seconds."
 *   />
 *
 * Renders to:
 *   No open positions yet.
 *   Press [L] Enable a strategy in DEMO to see virtual fills here…
 */
import type { ReactNode } from "react";
import { dispatchHotkey } from "../../lib/hotkeys";
import { KeystrokeHint } from "./KeystrokeHint";

export interface EmptyHintProps {
  summary: ReactNode;
  /** Lowercase character + optional ctrl/shift; passed to dispatchHotkey. */
  ctaKey?: string;
  ctaCtrl?: boolean;
  ctaShift?: boolean;
  /** Description of the CTA's action — rendered next to the kbd cap. */
  ctaLabel?: string;
  /** Additional copy after the CTA. */
  trailing?: ReactNode;
  /** Optional inline action that doesn't go through the hotkey
   * registry — fired on click instead. */
  onClick?: () => void;
}

export function EmptyHint({
  summary,
  ctaKey,
  ctaCtrl,
  ctaShift,
  ctaLabel,
  trailing,
  onClick,
}: EmptyHintProps) {
  const fireCta = () => {
    if (onClick) {
      onClick();
      return;
    }
    if (!ctaKey) return;
    dispatchHotkey(ctaKey, { ctrl: ctaCtrl, shift: ctaShift });
  };

  const displayKeys: string[] = [];
  if (ctaCtrl) displayKeys.push("Ctrl");
  if (ctaShift) displayKeys.push("Shift");
  if (ctaKey) displayKeys.push(ctaKey.toUpperCase());

  return (
    <div
      data-testid="empty-hint"
      style={{
        padding: "var(--sp-3)",
        color: "var(--text-tertiary)",
        fontSize: "var(--fs-sm)",
        textAlign: "center",
        lineHeight: 1.55,
      }}
    >
      <div style={{ marginBottom: ctaKey || onClick ? 6 : 0 }}>{summary}</div>
      {(ctaKey || onClick) && ctaLabel && (
        <div>
          Press{" "}
          <button
            type="button"
            onClick={fireCta}
            title={ctaLabel}
            style={{
              background: "none",
              border: 0,
              padding: 0,
              cursor: "pointer",
              font: "inherit",
              color: "inherit",
              display: "inline-flex",
              alignItems: "baseline",
              gap: 4,
            }}
          >
            <KeystrokeHint
              keys={displayKeys.length > 0 ? displayKeys : "?"}
              label={
                <span style={{ color: "var(--cyan)" }}>{ctaLabel}</span>
              }
            />
          </button>{" "}
          {trailing}
        </div>
      )}
    </div>
  );
}
