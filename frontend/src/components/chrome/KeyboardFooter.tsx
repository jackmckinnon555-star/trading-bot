/**
 * KeyboardFooter — persistent footer with hotkey hints.
 *
 * P.41.C N1 — every hint is now a clickable button that dispatches the
 * matching key via `dispatchHotkey()`. Click + keypress are equivalent
 * so operators discovering the footer can use it as a tappable nav
 * surface (mobile-friendly bonus).
 */
import { KeystrokeHint } from "../primitives/KeystrokeHint";
import { dispatchHotkey } from "../../lib/hotkeys";

interface KbdAction {
  /** Key character or named key (passed to KeyboardEvent + display). */
  key: string;
  /** Display label next to the kbd cap. */
  label: string;
  /** Modifiers — these display as separate kbd chips and are passed to the synthetic event. */
  ctrl?: boolean;
  shift?: boolean;
}

const ROUTE_HINTS: KbdAction[] = [
  // Single-page app — these route hotkeys are reserved but not yet
  // bound. Buttons remain clickable for forward-compat.
  { key: "2", label: "PAPER" },
  { key: "3", label: "SECTORS" },
  { key: "4", label: "STEPPER" },
  { key: "5", label: "LOGS" },
  { key: "6", label: "SIM" },
];

// P.41.M — every nav/control hotkey is Ctrl+Shift+letter to prevent
// accidental triggers and avoid browser-reserved Ctrl+letter combos.
const ACTION_HINTS: KbdAction[] = [
  { key: "K", ctrl: true, shift: true, label: "KILL" },
  { key: "P", ctrl: true, shift: true, label: "PAUSE" },
  { key: "R", ctrl: true, shift: true, label: "REFRESH" },
  { key: "S", ctrl: true, shift: true, label: "SETTINGS" },
  { key: "L", ctrl: true, shift: true, label: "STRATEGY LAB" },
  { key: "Q", ctrl: true, shift: true, label: "ASK AGENT" },
  { key: "k", ctrl: true, label: "COMMANDS" },
  { key: "?", shift: true, label: "HELP" },
];

function displayKeys(action: KbdAction): string[] {
  const parts: string[] = [];
  if (action.ctrl) parts.push("Ctrl");
  if (action.shift) parts.push("Shift");
  parts.push(action.key.toUpperCase());
  return parts;
}

function ClickableHint({ action }: { action: KbdAction }) {
  return (
    <button
      type="button"
      onClick={() =>
        dispatchHotkey(action.key, { ctrl: action.ctrl, shift: action.shift })
      }
      title={`Press ${displayKeys(action).join("+")}`}
      style={{
        background: "none",
        border: 0,
        padding: 0,
        cursor: "pointer",
        font: "inherit",
        color: "inherit",
      }}
    >
      <KeystrokeHint keys={displayKeys(action)} label={action.label} />
    </button>
  );
}

export function KeyboardFooter() {
  return (
    <footer
      style={{
        display: "flex",
        alignItems: "center",
        gap: "var(--sp-3)",
        padding: "0 var(--sp-3)",
        background: "var(--bg-panel)",
        borderTop: "1px solid var(--border-subtle)",
        fontSize: "var(--fs-xs)",
        color: "var(--text-tertiary)",
        overflow: "hidden",
      }}
    >
      <span
        style={{
          color: "var(--text-secondary)",
          letterSpacing: "0.08em",
        }}
      >
        ROUTES:
      </span>
      <span style={{ display: "inline-flex", gap: "var(--sp-2)" }}>
        {ROUTE_HINTS.map((h) => (
          <ClickableHint key={h.key} action={h} />
        ))}
      </span>

      <span
        style={{
          marginLeft: "var(--sp-3)",
          color: "var(--text-secondary)",
          letterSpacing: "0.08em",
        }}
      >
        ACTIONS:
      </span>
      <span
        style={{ display: "inline-flex", gap: "var(--sp-2)", flexWrap: "nowrap" }}
      >
        {ACTION_HINTS.map((h, i) => (
          <ClickableHint key={`${h.key}-${i}`} action={h} />
        ))}
      </span>
    </footer>
  );
}
