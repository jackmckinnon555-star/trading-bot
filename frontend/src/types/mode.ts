/**
 * Mode types — mirror /api/mode responses.
 *
 * Three runtime modes:
 *   DEMO  — virtual fills via DemoBroker; no broker required
 *   PAPER — Alpaca paper account (default)
 *   LIVE  — real money; gated by live-trading lock
 */
export type Mode = "DEMO" | "PAPER" | "LIVE";

/**
 * P.107 — the open book in the mode currently running. Leaving a mode does
 * not flatten, and every exit path downstream is mode-scoped, so the
 * switcher warns with these before the click.
 */
export interface OpenPositionBrief {
  count: number;
  symbols: string[];
  /** DEMO rows are virtual: no broker order, no real money. */
  virtual: boolean;
}

export interface ModeStatus {
  current: Mode;
  persisted: Mode | null;
  can_demo: boolean;
  can_paper: boolean;
  can_live: boolean;
  blockers: { live: string[] };
  broker: "demo" | "alpaca" | null;
  /** P.107 — what a switch away from `current` would walk away from. */
  open_positions?: OpenPositionBrief | null;
}

export interface ModeSwitchResult {
  ok: boolean;
  old_mode?: Mode;
  new_mode?: Mode;
  no_op?: boolean;
  rebuild?: unknown;
  /** P.107 — rows that were open in the mode just left. */
  orphaned_positions?: OpenPositionBrief | null;
}
