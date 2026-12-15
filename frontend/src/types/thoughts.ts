/**
 * P.51 — Bot thought-process types (GET /api/thoughts).
 */

export type ThoughtKind =
  | "gate"
  | "skip"
  | "candidate"
  | "emit"
  | "summary"
  | "info";

export type ThoughtEngine = "primary" | "baseline";

export interface Thought {
  seq: number;
  ts: string;
  strategy_id: string;
  kind: ThoughtKind;
  symbol: string | null;
  text: string;
  engine: ThoughtEngine;
}

export interface StrategyThoughtLine {
  strategy_id: string;
  enabled: boolean;
  thought: {
    ts: string;
    text: string;
    kind: ThoughtKind;
    engine: ThoughtEngine;
    seq: number;
  } | null;
  stale_s: number | null;
  // P.55 — set when the strategy could not register (missing
  // capability, e.g. "needs Anthropic key — add in Settings") or is
  // promotion-disabled. null/absent for healthy strategies.
  blocked_reason?: string | null;
}

export interface ThoughtsResponse {
  status: string;
  now: string;
  strategies: StrategyThoughtLine[];
  stream: Thought[];
  max_seq: number;
}
