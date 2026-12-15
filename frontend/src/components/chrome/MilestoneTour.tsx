/**
 * MilestoneTour — single-step spotlight on demand.
 *
 * Subscribes to the `tra:milestone` event (see lib/milestones.ts).
 * When fired AND the milestone is unseen, shows a tiny spotlight
 * tooltip on the matching selector. Auto-dismisses after 12 seconds
 * or on click anywhere.
 *
 * Unlike FirstRunTour, this:
 *  - does not block the page (no scrim — soft pulse only)
 *  - shows ONE step, not 5
 *  - does not require explicit advancement
 *  - fires from anywhere in the app via fireMilestone()
 */
import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import {
  isMilestoneUnseen,
  markMilestoneSeen,
  MILESTONE_STEPS,
  type MilestoneId,
  type MilestoneStep,
} from "../../lib/milestones";

interface AnchorRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
}

const AUTO_DISMISS_MS = 12_000;

export function MilestoneTour() {
  const [step, setStep] = useState<MilestoneStep | null>(null);
  const [rect, setRect] = useState<AnchorRect | null>(null);

  // Subscribe to milestone events.
  useEffect(() => {
    function handler(e: Event) {
      const id = (e as CustomEvent<MilestoneId>).detail;
      if (!id) return;
      if (!isMilestoneUnseen(id)) return;
      const next = MILESTONE_STEPS[id];
      if (!next) return;
      setStep(next);
    }
    window.addEventListener("tra:milestone", handler);
    return () => window.removeEventListener("tra:milestone", handler);
  }, []);

  // Find the target rect once the step is set; retry briefly.
  useEffect(() => {
    if (!step) return;
    let cancelled = false;
    let attempts = 0;
    function findTarget() {
      if (cancelled || !step) return;
      const el = document.querySelector(step.selector) as HTMLElement | null;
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
      } else if (attempts < 20) {
        attempts += 1;
        window.setTimeout(findTarget, 200);
      } else {
        // Selector never appeared — give up and dismiss without
        // marking seen, so it can retry later.
        setStep(null);
      }
    }
    findTarget();
    return () => {
      cancelled = true;
    };
  }, [step]);

  // Auto-dismiss timer.
  useEffect(() => {
    if (!step || !rect) return;
    const t = window.setTimeout(() => {
      dismiss(true);
    }, AUTO_DISMISS_MS);
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, rect]);

  function dismiss(markSeen: boolean) {
    if (step && markSeen) markMilestoneSeen(step.id);
    setStep(null);
    setRect(null);
  }

  if (!step || !rect) return null;

  const tooltipStyle = computeTooltipPosition(rect, step.placement);

  return createPortal(
    <div data-testid="milestone-tour">
      {/* Soft pulse ring — no full-screen scrim. */}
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
          boxShadow: "0 0 12px var(--cyan)",
          animation: "milestone-pulse 1.6s ease-out infinite",
        }}
      />
      <div
        role="status"
        aria-live="polite"
        aria-label={step.title}
        style={{
          position: "fixed",
          ...tooltipStyle,
          maxWidth: 320,
          padding: "var(--sp-3)",
          background: "var(--bg-panel)",
          border: "1px solid var(--cyan)",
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
          <strong style={{ fontSize: "var(--fs-md)" }}>{step.title}</strong>
          <span
            style={{
              color: "var(--text-tertiary)",
              fontSize: "var(--fs-xs)",
              fontFamily: "var(--font-mono)",
            }}
          >
            NEW
          </span>
        </div>
        <p
          style={{
            margin: 0,
            lineHeight: 1.5,
            color: "var(--text-secondary)",
          }}
        >
          {step.body}
        </p>
        <div
          style={{
            display: "flex",
            justifyContent: "flex-end",
            marginTop: "var(--sp-2)",
          }}
        >
          <button
            type="button"
            onClick={() => dismiss(true)}
            style={{
              background: "transparent",
              border: "1px solid var(--border-default)",
              color: "var(--text-secondary)",
              padding: "2px 10px",
              fontSize: "var(--fs-xs)",
              borderRadius: "var(--r-sm)",
              cursor: "pointer",
            }}
          >
            Got it
          </button>
        </div>
      </div>
      <style>{`
        @keyframes milestone-pulse {
          0%, 100% { box-shadow: 0 0 6px var(--cyan); }
          50% { box-shadow: 0 0 16px var(--cyan); }
        }
        @media (prefers-reduced-motion: reduce) {
          [data-testid="milestone-tour"] [aria-hidden="true"] {
            animation: none !important;
          }
        }
      `}</style>
    </div>,
    document.body,
  );
}

function computeTooltipPosition(
  rect: AnchorRect,
  placement: MilestoneStep["placement"],
): React.CSSProperties {
  const PADDING = 12;
  const TOOLTIP_W = 320;
  const TOOLTIP_H_EST = 140;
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
