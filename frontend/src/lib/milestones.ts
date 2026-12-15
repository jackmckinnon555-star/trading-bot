/**
 * Milestone tour primitives — P.41.C N2.
 *
 * The 5-step FirstRunTour fires once on first launch. Operators
 * frequently dismiss it before they unlock features (PAPER mode,
 * enabling a strategy, opening the support agent). This module
 * fires a tiny one-step spotlight at each unlock so the operator
 * sees what's now available WHEN they unlock it, not weeks later.
 *
 * Each milestone is gated by its own localStorage key so it fires
 * exactly once per install.
 *
 * Emit pattern (anywhere in the app):
 *   import { fireMilestone } from "../lib/milestones";
 *   fireMilestone("paper-unlock");
 *
 * The MilestoneTour component (mounted in AppFrame) listens for the
 * `tra:milestone` CustomEvent and renders the spotlight if the
 * milestone hasn't fired yet.
 */

export type MilestoneId =
  | "paper-unlock"
  | "strategy-on"
  | "agent-q"
  | "demo-30s-suggest-strategy";

export interface MilestoneStep {
  id: MilestoneId;
  selector: string;
  title: string;
  body: string;
  placement: "top" | "bottom" | "left" | "right";
}

export const MILESTONE_STEPS: Record<MilestoneId, MilestoneStep> = {
  "paper-unlock": {
    id: "paper-unlock",
    selector: '[data-tour="drawer-lab"]',
    title: "PAPER mode unlocked",
    body:
      "Real Alpaca paper feed is now live. Open Strategy Lab to enable " +
      "a cited strategy — your trades will use real prices but virtual " +
      "capital.",
    placement: "bottom",
  },
  "strategy-on": {
    id: "strategy-on",
    selector: '[data-tour="status-card"]',
    title: "Strategy enabled",
    body:
      "Watch the decision feed below — every entry, skip, and exit " +
      "shows up here within 1 second of the bot's decision.",
    placement: "right",
  },
  "agent-q": {
    id: "agent-q",
    selector: '[data-tour="drawer-support"]',
    title: "🤖 Support agent",
    body:
      "Press Q anytime to ask the agent to fix bugs, add features, or " +
      "explain code. In DEMO it auto-applies safe fixes; in LIVE it " +
      "queues for your approval.",
    placement: "bottom",
  },
  "demo-30s-suggest-strategy": {
    // P.41.F F7 — operator-facing nudge after 30s of DEMO with no
    // real strategy enabled. The first welcome card covers this on
    // first-paint; this milestone catches operators who dismissed it
    // and are now staring at virtual fills wondering "what's next?"
    id: "demo-30s-suggest-strategy",
    selector: '[data-tour="drawer-lab"]',
    title: "Ready for a real strategy?",
    body:
      "DEMO has been running 30 seconds with virtual capital. Press L " +
      "or click 📊 to enable a cited strategy — Calendar Seasonality " +
      "is the lowest-friction starter (no LLM key, no options approval).",
    placement: "bottom",
  },
};

const STORAGE_PREFIX = "tra:milestone:";

function storageKey(id: MilestoneId): string {
  return `${STORAGE_PREFIX}${id}`;
}

/** True if this milestone has not yet fired on this install. */
export function isMilestoneUnseen(id: MilestoneId): boolean {
  if (typeof window === "undefined") return false;
  try {
    return localStorage.getItem(storageKey(id)) !== "1";
  } catch {
    return false;
  }
}

/** Mark a milestone as seen — never shown again on this install. */
export function markMilestoneSeen(id: MilestoneId): void {
  if (typeof window === "undefined") return;
  try {
    localStorage.setItem(storageKey(id), "1");
  } catch {
    /* ignore */
  }
}

/** Test/cmdk helper — clear a milestone so it fires again. */
export function resetMilestone(id: MilestoneId): void {
  if (typeof window === "undefined") return;
  try {
    localStorage.removeItem(storageKey(id));
  } catch {
    /* ignore */
  }
}

/** Reset every milestone — used by the "Replay tour" cmdk command. */
export function resetAllMilestones(): void {
  for (const id of Object.keys(MILESTONE_STEPS) as MilestoneId[]) {
    resetMilestone(id);
  }
}

/**
 * Fire a milestone if it hasn't been seen. Idempotent — calling
 * twice in the same session shows the spotlight once.
 */
export function fireMilestone(id: MilestoneId): void {
  if (typeof window === "undefined") return;
  if (!isMilestoneUnseen(id)) return;
  // Don't mark seen here — the MilestoneTour marks seen when the
  // user dismisses or after the auto-dismiss timeout. That way an
  // event fired before the tour mounts is still rendered.
  window.dispatchEvent(
    new CustomEvent<MilestoneId>("tra:milestone", { detail: id }),
  );
}
