/**
 * useAppearance (P.94) — the dashboard's shell + world selection.
 *
 * Two orthogonal choices:
 *
 *   shell — "classic"    the dashboard exactly as it has always looked.
 *                        THE DEFAULT. Nothing about it changes.
 *           "instrument" the P.93 instrument cluster: the same content
 *                        rendered as instruments (core P&L numeral, risk
 *                        arc, session track, position chips, breaker
 *                        board) with a list/table twin behind every one.
 *
 *   world — which of the five approved visual worlds paints the
 *           instrument shell: swiss | night | phosphor | print | daylight.
 *
 * CRITICAL INVARIANT — classic must stay byte-identical.
 *
 * The world token blocks in `theme/worlds.css` are keyed on
 * `:root[data-world="..."]`, and this hook only ever WRITES `data-world`
 * while the shell is "instrument". In classic the attribute is absent, so
 * every world block is inert and the app resolves exactly the tokens it
 * always did. This matters more than it looks: the worlds also define
 * nine tokens the app references but `tokens.css` never declared
 * (`--bg-app` alone has 49 uses and currently resolves to nothing).
 * Declaring those globally would visibly change the classic design, so
 * they live ONLY inside the world blocks.
 *
 * Persistence: localStorage `tra:view-shell` / `tra:view-world`
 * (precedent: `tra:view-mode`). Cross-component sync via a CustomEvent
 * (precedent: `tra:view-mode-changed`) so the header control, the
 * Settings panel and the dashboard all react in the same frame.
 */
import { useCallback, useEffect, useState } from "react";

export type ViewShell = "classic" | "instrument";
export type ViewWorld = "swiss" | "night" | "phosphor" | "print" | "daylight";

export const VIEW_SHELL_KEY = "tra:view-shell";
export const VIEW_WORLD_KEY = "tra:view-world";
const APPEARANCE_EVENT = "tra:appearance-changed";

export const WORLDS: readonly ViewWorld[] = [
  "swiss",
  "night",
  "phosphor",
  "print",
  "daylight",
] as const;

/** Operator-facing labels + one-line descriptions for the pickers. */
export const WORLD_META: Record<ViewWorld, { label: string; blurb: string }> = {
  swiss: {
    label: "Swiss light",
    blurb: "Paper-gray bench, ink instruments. Red spent only on loss and danger.",
  },
  night: {
    label: "Night cockpit",
    blurb: "Deep navy, luminous needles and traces. The panel recedes, the data glows.",
  },
  phosphor: {
    label: "Phosphor",
    blurb: "Black glass and amber persistence. One substance at different brightnesses.",
  },
  print: {
    label: "Print ledger",
    blurb: "Letterpress numerals and engraved dials on warm paper.",
  },
  daylight: {
    label: "Soft daylight",
    blurb: "White surfaces, soft shadows, humanist type. The friendliest read.",
  },
};

export interface Appearance {
  shell: ViewShell;
  world: ViewWorld;
}

function isWorld(v: unknown): v is ViewWorld {
  return typeof v === "string" && (WORLDS as readonly string[]).includes(v);
}

export function readAppearance(): Appearance {
  let shell: ViewShell = "classic";
  let world: ViewWorld = "swiss";
  try {
    // Anything that is not exactly "instrument" falls back to classic —
    // the default must survive garbage, quota errors and SSR.
    shell = localStorage.getItem(VIEW_SHELL_KEY) === "instrument"
      ? "instrument"
      : "classic";
    const w = localStorage.getItem(VIEW_WORLD_KEY);
    if (isWorld(w)) world = w;
  } catch {
    /* ignore */
  }
  return { shell, world };
}

/**
 * Reflect the choice onto <html>. `data-world` is set ONLY in the
 * instrument shell so the world token blocks can never touch classic.
 */
export function applyAppearance(a: Appearance): void {
  try {
    const el = document.documentElement;
    if (a.shell === "instrument") {
      el.setAttribute("data-view", "instrument");
      el.setAttribute("data-world", a.world);
    } else {
      el.removeAttribute("data-view");
      el.removeAttribute("data-world");
    }
  } catch {
    /* ignore (SSR / detached document) */
  }
}

export function writeAppearance(a: Appearance): void {
  try {
    localStorage.setItem(VIEW_SHELL_KEY, a.shell);
    localStorage.setItem(VIEW_WORLD_KEY, a.world);
  } catch {
    /* ignore quota / SSR errors */
  }
  applyAppearance(a);
  window.dispatchEvent(new CustomEvent<Appearance>(APPEARANCE_EVENT, { detail: a }));
}

export interface UseAppearance extends Appearance {
  setShell: (s: ViewShell) => void;
  setWorld: (w: ViewWorld) => void;
  set: (a: Appearance) => void;
  /** True when the instrument shell is active — convenience for gating. */
  instrument: boolean;
}

export function useAppearance(): UseAppearance {
  const [state, setState] = useState<Appearance>(() => readAppearance());

  useEffect(() => {
    function onChange(e: Event) {
      const a = (e as CustomEvent<Appearance>).detail;
      if (!a) return;
      if (a.shell !== "classic" && a.shell !== "instrument") return;
      if (!isWorld(a.world)) return;
      setState({ shell: a.shell, world: a.world });
    }
    window.addEventListener(APPEARANCE_EVENT, onChange);
    return () => window.removeEventListener(APPEARANCE_EVENT, onChange);
  }, []);

  const set = useCallback((a: Appearance) => {
    setState(a);
    writeAppearance(a);
  }, []);

  const setShell = useCallback(
    (s: ViewShell) => {
      setState((prev) => {
        const next = { ...prev, shell: s };
        writeAppearance(next);
        return next;
      });
    },
    [],
  );

  const setWorld = useCallback((w: ViewWorld) => {
    // Picking a world implies you want to see it.
    const next: Appearance = { shell: "instrument", world: w };
    setState(next);
    writeAppearance(next);
  }, []);

  return { ...state, instrument: state.shell === "instrument", setShell, setWorld, set };
}
