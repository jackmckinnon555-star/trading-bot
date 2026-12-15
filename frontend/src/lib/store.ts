/**
 * Zustand store — owns all live (WebSocket-driven) state.
 *
 * Caps per plan §3.1 / Step 9 acceptance:
 *   SCANNER → 50 entries
 *   LOGS    → 1000 entries
 *   EQUITY  → 1000 entries
 *   NEWS    → 200 entries
 *
 * REST data lives in React Query cache (see queryClient.ts) — this store is
 * exclusively for WebSocket-streamed slices.
 *
 * The `bindStoreToWs()` function wires the WS singleton (lib/ws.ts) to this
 * store. App.tsx (Step 10) calls it once at mount.
 */
import { create } from "zustand";
import { subscribeWithSelector } from "zustand/middleware";
import {
  type ConnectionState,
  subscribeConnectionState,
  subscribeFrames,
  subscribeTopics,
} from "./ws";
import type {
  EquityEvent,
  HealthEvent,
  LogEvent,
  PositionsEvent,
  RegimeEvent,
  ScannerEvent,
  Topic,
  WsFrame,
} from "../types/ws";

// ─────────────────────────────────────────────────────────────────────────
// State shape
// ─────────────────────────────────────────────────────────────────────────

interface StoreState {
  /** Connection state, pulled from the singleton WS client. */
  connection: ConnectionState;

  scanner: ScannerEvent[];
  positions: Record<string, PositionsEvent>;
  equity: EquityEvent[];
  logs: LogEvent[];
  regime: RegimeEvent | null;
  health: HealthEvent | null;
  /** Per-topic last-seen seq for the StatusFooter. */
  lastSeq: Partial<Record<Topic, number>>;

  // ── actions ──
  setConnection: (s: ConnectionState) => void;
  appendScanner: (ev: ScannerEvent) => void;
  upsertPosition: (ev: PositionsEvent) => void;
  removePosition: (symbol: string) => void;
  appendEquity: (ev: EquityEvent) => void;
  appendLog: (ev: LogEvent) => void;
  setRegime: (ev: RegimeEvent) => void;
  setHealth: (ev: HealthEvent) => void;
  noteSeq: (topic: Topic, seq: number) => void;
  reset: () => void;
}

// Caps
const SCANNER_CAP = 50;
const LOGS_CAP = 1_000;
const EQUITY_CAP = 1_000;

const initialState = {
  connection: "idle" as ConnectionState,
  scanner: [] as ScannerEvent[],
  positions: {} as Record<string, PositionsEvent>,
  equity: [] as EquityEvent[],
  logs: [] as LogEvent[],
  regime: null as RegimeEvent | null,
  health: null as HealthEvent | null,
  lastSeq: {} as Partial<Record<Topic, number>>,
};

export const useStore = create<StoreState>()(
  subscribeWithSelector((set) => ({
    ...initialState,

    setConnection: (connection) => set({ connection }),

    appendScanner: (ev) =>
      set((s) => ({
        scanner: [ev, ...s.scanner].slice(0, SCANNER_CAP),
      })),

    upsertPosition: (ev) =>
      set((s) => ({ positions: { ...s.positions, [ev.symbol]: ev } })),

    removePosition: (symbol) =>
      set((s) => {
        if (!(symbol in s.positions)) return s;
        const next = { ...s.positions };
        delete next[symbol];
        return { positions: next };
      }),

    appendEquity: (ev) =>
      set((s) => {
        const next = [...s.equity, ev];
        if (next.length > EQUITY_CAP) next.splice(0, next.length - EQUITY_CAP);
        return { equity: next };
      }),

    appendLog: (ev) =>
      set((s) => {
        const next = [...s.logs, ev];
        if (next.length > LOGS_CAP) next.splice(0, next.length - LOGS_CAP);
        return { logs: next };
      }),

    setRegime: (regime) => set({ regime }),
    setHealth: (health) => set({ health }),

    noteSeq: (topic, seq) =>
      set((s) => ({ lastSeq: { ...s.lastSeq, [topic]: seq } })),

    reset: () => set(initialState),
  })),
);

// ─────────────────────────────────────────────────────────────────────────
// Selectors (memo-friendly: same identity across renders)
// ─────────────────────────────────────────────────────────────────────────

export const selectConnection = (s: StoreState) => s.connection;
export const selectScanner = (s: StoreState) => s.scanner;
export const selectPositions = (s: StoreState) => s.positions;
export const selectEquity = (s: StoreState) => s.equity;
export const selectLogs = (s: StoreState) => s.logs;
export const selectRegime = (s: StoreState) => s.regime;
export const selectHealth = (s: StoreState) => s.health;

// ─────────────────────────────────────────────────────────────────────────
// WS → Store bridge
// ─────────────────────────────────────────────────────────────────────────

function dispatch(frame: WsFrame) {
  // PING/PONG handled inside ws.ts; only data frames reach this dispatcher.
  if (frame.topic === "PING" || frame.topic === "PONG") return;
  const { topic, payload, seq } = frame;
  const s = useStore.getState();
  s.noteSeq(topic, seq);

  switch (topic) {
    case "SCANNER":
      s.appendScanner(payload as ScannerEvent);
      break;
    case "POSITIONS": {
      const ev = payload as PositionsEvent & { closed?: boolean };
      if (ev.closed) {
        s.removePosition(ev.symbol);
      } else {
        s.upsertPosition(ev);
      }
      break;
    }
    case "EQUITY":
      s.appendEquity(payload as EquityEvent);
      break;
    case "LOGS":
      s.appendLog(payload as LogEvent);
      break;
    case "REGIME":
      s.setRegime(payload as RegimeEvent);
      break;
    case "HEALTH":
      s.setHealth(payload as HealthEvent);
      break;
    case "TRADES":
    case "OPTIMIZER":
    case "EVOLUTION":
    case "HEATMAP":
    case "NEWS":
    case "OVERRIDES":
    case "KPI":
    case "SIMULATOR":
    // P.31 F9 — added to Pattern A path so the dispatch is
    // exhaustive over all published topics.
    case "COUNTERFACTUAL":
    case "LIFECYCLE":
    case "FREEZE":
      // These topics use Pattern A (React Query invalidation) — wired in the
      // hooks in lib/hooks/* once those land. For now we still bump lastSeq
      // above so the footer status accurately reflects activity.
      break;
    default: {
      // Exhaustiveness check.
      const _never: never = topic;
      void _never;
    }
  }
}

let cleanupBindings: Array<() => void> = [];

/**
 * Wire WS → store. Returns a cleanup function. App.tsx mounts this once;
 * StrictMode double-invoke is safe because acquire/subscribe/etc. are all
 * ref-counted internally.
 */
export function bindStoreToWs(
  acquireFn: () => () => void = () => () => {},
  topicsToSubscribe?: Topic[],
): () => void {
  const releaseConn = acquireFn();
  const offFrames = subscribeFrames(dispatch);
  const offState = subscribeConnectionState((s) =>
    useStore.getState().setConnection(s),
  );
  const offTopics = topicsToSubscribe
    ? subscribeTopics(topicsToSubscribe)
    : () => {};

  const cleanup = () => {
    offTopics();
    offFrames();
    offState();
    releaseConn();
  };
  cleanupBindings.push(cleanup);
  return cleanup;
}

/** Test-only helper: cleanup all bindings + reset store. */
export function __resetStoreForTests() {
  cleanupBindings.forEach((c) => c());
  cleanupBindings = [];
  useStore.getState().reset();
}
