/**
 * FirstRunTour — 9-step popover walkthrough for first-launch operators.
 *
 * Per pivot plan §P.33 + §P.56 (+P.77.C5 hero/view-toggle steps).
 * Highlights the dashboard's primary surfaces with non-blocking spotlight
 * overlays; skippable; dismissed state persists to localStorage so it
 * never re-shows.
 *
 * Steps target DOM nodes by `data-tour="..."` attributes that are
 * added to the relevant components (QuickRundown, StatusCard,
 * mode pill in ModeSwitcher, plus drawer buttons in AppFrame).
 *
 * Accessibility:
 *  - role="dialog" + aria-label on the tooltip
 *  - Esc closes (dismisses tour)
 *  - Skip button always reachable by Tab
 */
import { useEffect, useState } from "react";
import { createPortal } from "react-dom";

interface TourStep {
  id: string;
  selector: string;
  title: string;
  body: string;
  placement: "top" | "bottom" | "left" | "right";
}

const TOUR_STEPS: TourStep[] = [
  // P.77.C5 — the money answer comes FIRST: the hero card is the one
  // thing a new operator needs to read.
  {
    id: "hero",
    selector: '[data-tour="hero-card"]',
    title: "Your money answer",
    body:
      "The first thing to read, every time: is this system up or down " +
      "today, and is the bot OK? These figures count only trades this app " +
      "placed; Settings → Header P/L switches every P/L headline to the " +
      "whole account. If the bot needs attention, the reason shows here in " +
      "plain English.",
    placement: "bottom",
  },
  {
    id: "view-toggle",
    selector: '[data-tour="view-toggle"]',
    title: "Simple / Advanced view",
    body:
      "The dashboard starts in SIMPLE view — just the essentials. One " +
      "click here shows every advanced panel (the bot's live thinking " +
      "feed, statistics, attribution, correlations). Your choice is " +
      "remembered.",
    placement: "bottom",
  },
  {
    id: "rundown",
    selector: '[data-tour="quick-rundown"]',
    title: "Quick Rundown",
    body:
      "Your 60-second snapshot. P&L on the left, live OHLC charts of " +
      "what the bot is trading on the right. Updates in real time.",
    placement: "bottom",
  },
  {
    id: "status",
    selector: '[data-tour="status-card"]',
    title: "Status + Decisions",
    body:
      "Bot state on the left (RUNNING / PAUSED / KILLED). The decision " +
      "feed shows entries, skips, and exits. In DEMO, the parallel " +
      "BASELINE subsystem also auto-trades a virtual $10k book per " +
      "strategy — those rows carry an amber BASELINE pill.",
    placement: "right",
  },
  {
    id: "lab",
    selector: '[data-tour="drawer-lab"]',
    title: "Strategy Lab (Ctrl+Shift+L)",
    body:
      // P.79 C17 — start-unlocked (P.76): every scored strategy places
      // paper capital from boot; only a poor record locks one to $0. The
      // old "only PAIRS/ORB place capital, the rest observe at $0" copy was
      // the pre-P.76 seed model.
      // P.78.B2 — EARNINGS_SHORT_VOL is BLOCKED without a Finnhub key
      // (WHAT'S GATED), same as the LLM event strategy without Anthropic.
      "All strategies live here. In DEMO they trade real-time market " +
      "data (built-in Alpaca feed) with virtual fills — honest P&L, no " +
      "real money. Every scored strategy starts UNLOCKED and places paper " +
      "capital from boot; a strong realized record marks it PROVEN, and a " +
      "strategy that performs poorly is LOCKED to $0 until it re-earns an " +
      "edge. EARNINGS_SHORT_VOL and the LLM event strategy stay BLOCKED " +
      "until you add a Finnhub / Anthropic key — they show under WHAT'S " +
      "GATED with the reason. MOMENTUM_DEMO is a visual heartbeat (no orders).",
    placement: "bottom",
  },
  {
    id: "settings",
    selector: '[data-tour="drawer-settings"]',
    title: "Settings (Ctrl+Shift+S)",
    body:
      "DEMO and PAPER work out of the box — a shared Alpaca paper key " +
      "is built into the app. Add your own Alpaca key to trade your own " +
      "paper account (required for LIVE; also gives you your own data " +
      "quota). Anthropic key (optional, ~$0.17/mo for daily reports; " +
      "LLM_EVENT usage is metered with a $250/30-day cap) unlocks the " +
      "LLM event-driven strategy. One more thing worth knowing: closing " +
      "the app window does NOT stop the bot — it keeps running in the " +
      "system tray. Quit from the tray icon or Settings → Quit TRA " +
      "Trading.",
    placement: "bottom",
  },
  {
    id: "mode",
    selector: '[data-tour="mode-pill"]',
    title: "Mode pill",
    body:
      "DEMO = virtual money on a real-time data feed (where you are " +
      "now) — no setup. PAPER = real Alpaca paper account, real fills, " +
      "virtual capital — works out of the box via the built-in shared " +
      "key (your own key optional). LIVE = real money, requires your " +
      "own Alpaca keys + the live-trading lock + 30 days of paper history + " +
      "manual unlock flag.",
    placement: "bottom",
  },
  // P.41.E E11 — surface the audit drawer + the shift-click diff
  // affordance so new operators discover forensics on day 1.
  {
    id: "audit",
    selector: '[data-tour="drawer-audit"]',
    title: "Audit drawer (Ctrl+Shift+A)",
    body:
      "Every state-change is hash-chained here. Tip: shift-click any " +
      "two rows to see the engine_state diff between those moments — " +
      "the most powerful forensic tool in the bot.",
    placement: "bottom",
  },
  // P.46.A.8 — close the tour by pointing at the help drawer button
  // (where the hotkey cheat-sheet + troubleshooting lives). P.46.E
  // fixed the selector — was duplicating step 1's "quick-rundown"
  // anchor by mistake, which spotlighted the wrong element.
  {
    id: "hotkeys",
    selector: '[data-tour="drawer-help"]',
    title: "Hotkeys + Help",
    body:
      "Press Shift+? anytime to see the full hotkey list. Ctrl+K opens " +
      "the command palette. Click here (or press Ctrl+Shift+H) for the " +
      "in-app help drawer with common-issue troubleshooting.",
    placement: "bottom",
  },
];

// P.77.C5 — v3: hero-first + view-toggle steps added.
const STORAGE_KEY = "tra:first_run_tour_done:v3";

interface AnchorRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
}

export function FirstRunTour() {
  const [step, setStep] = useState<number>(0);
  const [active, setActive] = useState<boolean>(() => {
    try {
      return typeof window !== "undefined"
        ? localStorage.getItem(STORAGE_KEY) !== "1"
        : false;
    } catch {
      return false;
    }
  });
  const [rect, setRect] = useState<AnchorRect | null>(null);
  const [tick, setTick] = useState(0); // re-poll selector

  // Wait briefly after mount, then poll for the target selector. Dashboard
  // renders panels asynchronously (Suspense + lazy chunks); the target
  // may not be mounted on the first frame.
  useEffect(() => {
    if (!active) return;
    const current = TOUR_STEPS[step];
    if (!current) {
      finish();
      return;
    }
    const findTarget = () => {
      const el = document.querySelector(current.selector) as HTMLElement | null;
      if (el) {
        const r = el.getBoundingClientRect();
        setRect({
          left: r.left,
          top: r.top,
          right: r.right,
          bottom: r.bottom,
          width: r.width,
          height: r.height,
        });
        return true;
      }
      setRect(null);
      return false;
    };
    findTarget();
    if (!rect) {
      // Try again every 250ms for up to 5s.
      const interval = window.setInterval(() => {
        if (findTarget() || tick > 20) {
          window.clearInterval(interval);
        }
        setTick((t) => t + 1);
      }, 250);
      return () => window.clearInterval(interval);
    }
    return () => {};
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, step, tick]);

  // Esc to dismiss.
  useEffect(() => {
    if (!active) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        finish();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active]);

  if (!active) return null;
  const current = TOUR_STEPS[step];
  if (!current) return null;
  if (!rect) {
    // Selector not found yet — render nothing (will retry).
    return null;
  }

  const advance = () => {
    if (step < TOUR_STEPS.length - 1) {
      setStep(step + 1);
      setRect(null);
      setTick(0);
    } else {
      finish();
    }
  };

  const skip = () => finish();

  function finish() {
    try {
      localStorage.setItem(STORAGE_KEY, "1");
    } catch {
      /* ignore */
    }
    setActive(false);
  }

  const tooltipStyle = computeTooltipPosition(rect, current.placement);

  return createPortal(
    <div data-testid="first-run-tour">
      {/* Backdrop */}
      <div
        onClick={skip}
        aria-hidden="true"
        style={{
          position: "fixed",
          inset: 0,
          background: "rgba(0,0,0,0.55)",
          zIndex: 9998,
          cursor: "pointer",
        }}
      />
      {/* Spotlight ring around target */}
      <div
        aria-hidden="true"
        style={{
          position: "fixed",
          left: rect.left - 6,
          top: rect.top - 6,
          width: rect.width + 12,
          height: rect.height + 12,
          border: "2px solid var(--cyan)",
          borderRadius: "var(--r-md)",
          pointerEvents: "none",
          zIndex: 9999,
          boxShadow: "0 0 0 9999px rgba(0,0,0,0.55)",
        }}
      />
      {/* Tooltip */}
      <div
        role="dialog"
        aria-modal="true"
        aria-label={current.title}
        style={{
          position: "fixed",
          ...tooltipStyle,
          maxWidth: 360,
          padding: "var(--sp-3)",
          background: "var(--bg-panel)",
          border: "1px solid var(--border-default)",
          borderRadius: "var(--r-md)",
          color: "var(--text-primary)",
          fontSize: "var(--fs-sm)",
          zIndex: 10000,
          boxShadow: "0 4px 16px rgba(0,0,0,0.5)",
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "baseline",
            marginBottom: "var(--sp-2)",
          }}
        >
          <strong style={{ fontSize: "var(--fs-md)" }}>{current.title}</strong>
          <span
            style={{
              color: "var(--text-tertiary)",
              fontSize: "var(--fs-xs)",
              fontFamily: "var(--font-mono)",
            }}
          >
            {step + 1} / {TOUR_STEPS.length}
          </span>
        </div>
        <p
          style={{
            margin: 0,
            lineHeight: 1.5,
            color: "var(--text-secondary)",
          }}
        >
          {current.body}
        </p>
        <div
          style={{
            display: "flex",
            justifyContent: "flex-end",
            gap: "var(--sp-2)",
            marginTop: "var(--sp-3)",
          }}
        >
          <button
            type="button"
            onClick={skip}
            style={{
              background: "transparent",
              border: "1px solid var(--border-default)",
              color: "var(--text-secondary)",
              padding: "4px 12px",
              fontSize: "var(--fs-xs)",
              borderRadius: "var(--r-sm)",
              cursor: "pointer",
            }}
          >
            Skip tour
          </button>
          <button
            type="button"
            onClick={advance}
            autoFocus
            style={{
              background: "var(--cyan)",
              border: "1px solid var(--cyan)",
              color: "var(--bg-base)",
              padding: "4px 12px",
              fontSize: "var(--fs-xs)",
              fontWeight: 600,
              borderRadius: "var(--r-sm)",
              cursor: "pointer",
            }}
          >
            {step === TOUR_STEPS.length - 1 ? "Finish" : "Next →"}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

function computeTooltipPosition(
  rect: AnchorRect,
  placement: TourStep["placement"],
): React.CSSProperties {
  const PADDING = 12;
  const TOOLTIP_W = 360;
  const TOOLTIP_H_EST = 180;
  switch (placement) {
    case "top":
      return {
        left: clamp(rect.left, 8, window.innerWidth - TOOLTIP_W - 8),
        top: Math.max(8, rect.top - TOOLTIP_H_EST - PADDING),
      };
    case "bottom":
      return {
        left: clamp(rect.left, 8, window.innerWidth - TOOLTIP_W - 8),
        top: rect.bottom + PADDING,
      };
    case "left":
      return {
        left: Math.max(8, rect.left - TOOLTIP_W - PADDING),
        top: clamp(rect.top, 8, window.innerHeight - TOOLTIP_H_EST - 8),
      };
    case "right":
      return {
        left: rect.right + PADDING,
        top: clamp(rect.top, 8, window.innerHeight - TOOLTIP_H_EST - 8),
      };
  }
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v));
}

/** Test-only export for dismissing the tour from outside (e.g. tests). */
export function _resetFirstRunTour() {
  try {
    localStorage.removeItem(STORAGE_KEY);
  } catch {
    /* ignore */
  }
}
