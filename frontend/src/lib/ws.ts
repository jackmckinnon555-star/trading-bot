/**
 * WebSocket client — singleton, ref-counted, per plan §3.1.
 *
 * Acceptance (Step 9):
 *   - Exponential backoff reconnect 1s..60s with 50% jitter.
 *   - StrictMode-safe: useWsConnection() with ref-counting prevents the
 *     double-invoke from opening two sockets.
 *   - Per-topic dispatch routes to handlers registered by the store.
 *   - Server-initiated PING every 15s; we reply PONG within the same tick.
 *
 * Wire protocol (matches backend/app/api/ws.py):
 *   client → server : { type: "subscribe"|"unsubscribe"|"PONG"|"PING", ... }
 *   server → client : { topic, ts, seq, payload }   (PING/PONG also use this)
 */
import type { ClientCmd, Topic, WsFrame } from "../types/ws";

export type FrameHandler = (frame: WsFrame) => void;
export type ConnectionState =
  | "idle"
  | "connecting"
  | "open"
  | "reconnecting"
  | "closed";

interface InternalState {
  ws: WebSocket | null;
  url: string;
  state: ConnectionState;
  reconnectAttempts: number;
  reconnectTimer: ReturnType<typeof setTimeout> | null;
  refCount: number;
  handlers: Set<FrameHandler>;
  stateListeners: Set<(s: ConnectionState) => void>;
  pendingTopics: Set<Topic>;
  /** Last-known seq per topic for gap detection (forces resync on hole). */
  lastSeq: Record<string, number>;
}

const RECONNECT_BASE_MS = 1_000;
const RECONNECT_CAP_MS = 60_000;
const JITTER = 0.5;
// P.31 F5 — On a fresh PyInstaller cold-extract, uvicorn can take
// 5-12s to bind the port. The frontend bundle loads + WS client tries
// to connect immediately → ECONNREFUSED → exponential backoff starts
// at 1s. By the time uvicorn is up, the FE is on attempt #3 with ~4s
// delay and the splash sticks. Solution: during the first 6s after
// page load, retry every 250ms instead of using exponential backoff.
// Afterwards (real outage scenario), backoff resumes as before.
const BOOT_GRACE_MS = 6_000;
const BOOT_GRACE_RETRY_MS = 250;
const bootGraceUntil = Date.now() + BOOT_GRACE_MS;

function buildUrl(token?: string): string {
  if (typeof window === "undefined") return "";
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const host = window.location.host;
  const qs = token ? `?token=${encodeURIComponent(token)}` : "";
  return `${proto}//${host}/ws${qs}`;
}

function backoffDelay(attempt: number): number {
  // P.31 F5 — fast retry during boot grace window so we catch
  // uvicorn the moment it binds, instead of waiting for the
  // exponential backoff to claw back from a failed first attempt.
  if (Date.now() < bootGraceUntil) {
    return BOOT_GRACE_RETRY_MS;
  }
  const exp = Math.min(
    RECONNECT_CAP_MS,
    RECONNECT_BASE_MS * 2 ** Math.max(0, attempt - 1),
  );
  const jitter = exp * JITTER * (Math.random() - 0.5) * 2;
  return Math.max(RECONNECT_BASE_MS, exp + jitter);
}

const state: InternalState = {
  ws: null,
  url: buildUrl(),
  state: "idle",
  reconnectAttempts: 0,
  reconnectTimer: null,
  refCount: 0,
  handlers: new Set(),
  stateListeners: new Set(),
  pendingTopics: new Set(),
  lastSeq: {},
};

function setState(s: ConnectionState) {
  if (state.state === s) return;
  state.state = s;
  state.stateListeners.forEach((cb) => cb(s));
}

function send(cmd: ClientCmd) {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify(cmd));
  }
}

function open() {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) return;
  if (state.ws && state.ws.readyState === WebSocket.CONNECTING) return;
  setState(state.reconnectAttempts > 0 ? "reconnecting" : "connecting");

  let ws: WebSocket;
  try {
    ws = new WebSocket(state.url);
  } catch (err) {
    console.error("ws.connect_failed", err);
    scheduleReconnect();
    return;
  }
  state.ws = ws;

  ws.addEventListener("open", () => {
    // A socket replaced by a later open() (release then re-acquire) must
    // not subscribe too, or every frame would reach the handlers twice.
    if (state.ws !== ws) {
      ws.close();
      return;
    }
    state.reconnectAttempts = 0;
    // A new connection may be to a restarted backend whose per-topic seq
    // counters start again at 1; don't report that as a gap.
    state.lastSeq = {};
    setState("open");
    if (state.pendingTopics.size > 0) {
      send({
        type: "subscribe",
        topics: Array.from(state.pendingTopics) as Topic[],
      });
    }
  });

  ws.addEventListener("message", (ev) => {
    if (state.ws !== ws) return;
    let frame: WsFrame;
    try {
      frame = JSON.parse(ev.data) as WsFrame;
    } catch {
      console.warn("ws.malformed_message", ev.data);
      return;
    }
    if (frame.topic === "PING") {
      send({ type: "PONG" });
      return;
    }
    if (frame.topic === "PONG") {
      return;
    }
    // Gap detection: log + bump store, but don't drop the frame.
    const last = state.lastSeq[frame.topic];
    if (typeof last === "number" && frame.seq > last + 1) {
      console.warn("ws.seq_gap", {
        topic: frame.topic,
        last,
        got: frame.seq,
      });
    }
    state.lastSeq[frame.topic] = frame.seq;
    state.handlers.forEach((h) => {
      try {
        h(frame);
      } catch (err) {
        console.error("ws.handler_error", err);
      }
    });
  });

  ws.addEventListener("close", (ev) => {
    // An old socket closing after its replacement opened must not drop
    // the replacement's reference or schedule a second connection.
    if (state.ws !== ws) return;
    state.ws = null;
    if (ev.code === 4001) {
      console.error("ws.auth_rejected");
      setState("closed");
      return;
    }
    setState("reconnecting");
    scheduleReconnect();
  });

  ws.addEventListener("error", (err) => {
    console.warn("ws.error", err);
    // Browser fires close after error — let the close handler reconnect.
  });
}

function scheduleReconnect() {
  if (state.refCount === 0) {
    setState("closed");
    return;
  }
  if (state.reconnectTimer) clearTimeout(state.reconnectTimer);
  state.reconnectAttempts += 1;
  const delay = backoffDelay(state.reconnectAttempts);
  state.reconnectTimer = setTimeout(() => {
    state.reconnectTimer = null;
    open();
  }, delay);
}

/** Acquire a ref. Returns a release() function. Idempotent per call site. */
export function acquireWsConnection(): () => void {
  state.refCount += 1;
  if (state.refCount === 1) {
    open();
  }
  let released = false;
  return () => {
    if (released) return;
    released = true;
    state.refCount -= 1;
    if (state.refCount === 0) {
      if (state.reconnectTimer) {
        clearTimeout(state.reconnectTimer);
        state.reconnectTimer = null;
      }
      if (state.ws) {
        try {
          state.ws.close(1000, "client released");
        } catch {
          /* ignore */
        }
        state.ws = null;
      }
      setState("idle");
    }
  };
}

export function subscribeFrames(handler: FrameHandler): () => void {
  state.handlers.add(handler);
  return () => state.handlers.delete(handler);
}

export function subscribeConnectionState(
  cb: (s: ConnectionState) => void,
): () => void {
  state.stateListeners.add(cb);
  cb(state.state);
  return () => state.stateListeners.delete(cb);
}

export function getConnectionState(): ConnectionState {
  return state.state;
}

export function subscribeTopics(topics: Topic[]): () => void {
  topics.forEach((t) => state.pendingTopics.add(t));
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    send({ type: "subscribe", topics });
  }
  return () => {
    topics.forEach((t) => state.pendingTopics.delete(t));
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      send({ type: "unsubscribe", topics });
    }
  };
}

/** Test-only: reset internal state (used by Vitest). */
export function __resetWsForTests() {
  if (state.reconnectTimer) clearTimeout(state.reconnectTimer);
  state.ws?.close();
  state.ws = null;
  state.state = "idle";
  state.reconnectAttempts = 0;
  state.reconnectTimer = null;
  state.refCount = 0;
  state.handlers.clear();
  state.stateListeners.clear();
  state.pendingTopics.clear();
  state.lastSeq = {};
}
