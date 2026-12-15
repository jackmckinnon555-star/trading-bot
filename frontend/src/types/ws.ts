/**
 * WebSocket frame types — must match backend/app/ws/topics.py and messages.py.
 *
 * Server frame envelope: { topic, ts, seq, payload }.
 * Per plan §7, payload schema is per-topic (defined inline below).
 */

export const TOPICS = [
  "SCANNER",
  "POSITIONS",
  "EQUITY",
  "REGIME",
  "TRADES",
  "LOGS",
  "OPTIMIZER",
  "EVOLUTION",
  "HEATMAP",
  "HEALTH",
  "NEWS",
  "OVERRIDES",
  "KPI",
  "SIMULATOR",
  // P.31 F9 — backend publishes these from the P.28 learning
  // architecture but the frontend was silently dropping them at
  // the dispatch default case. Adding to the Topic union routes
  // them through the normal Pattern A invalidation path.
  "COUNTERFACTUAL",
  "LIFECYCLE",
  "FREEZE",
] as const;

export type Topic = (typeof TOPICS)[number];

/** All inbound frames — sentinels (PING/PONG) are NOT in the Topic union. */
export type WsFrame =
  | DataFrame
  | { topic: "PING"; ts: string; seq: number; payload: Record<string, never> }
  | { topic: "PONG"; ts: string; seq: number; payload: Record<string, never> };

export interface DataFrame {
  topic: Topic;
  ts: string;
  seq: number;
  payload: unknown; // Per-topic payloads typed at consumer site.
}

/** Outbound (client → server) commands. */
export type ClientCmd =
  | { type: "subscribe"; topics: Topic[] }
  | { type: "unsubscribe"; topics: Topic[] | null }
  | { type: "PONG" }
  | { type: "PING" };

// Per-topic payloads (inferred at consumer call sites; declared here for docs).
export interface ScannerEvent {
  symbol: string;
  score: number;
  tags: string[];
  ts: string;
}

export interface PositionsEvent {
  symbol: string;
  qty: number;
  entry_price: number;
  current_price: number;
  unrealized_pnl: number;
  unrealized_pnl_pct: number;
}

export interface EquityEvent {
  ts: string;
  realized_pnl: number;
  unrealized_pnl: number;
  combined_pnl: number;
  open_positions: number;
}

export interface LogEvent {
  ts: string;
  level: "DEBUG" | "INFO" | "WARN" | "ERROR" | "NOTIFY" | "CRITICAL";
  module: string;
  message: string;
  ctx?: Record<string, unknown>;
}

export interface RegimeEvent {
  regime: "BULL" | "BEAR" | "CHOPPY" | "RISK_OFF" | "BACKTEST" | "UNKNOWN";
  vix: number | null;
  spy_pct: number | null;
  breadth_pct: number | null;
  dispersion: number | null;
  started_at: string;
  reason?: string;
}

export interface HealthEvent {
  status: "OK" | "DEGRADED" | "DOWN";
  alpaca: "OK" | "RECONNECTING" | "DOWN";
  ws_clients: number;
  uptime_seconds: number;
}
