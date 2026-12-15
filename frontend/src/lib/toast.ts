/**
 * Toast notification API (P.37 §B1).
 *
 * Singleton in-memory queue with subscribe/notify. The `<ToastSystem />`
 * component subscribes once at AppFrame; any code path can call
 * `toast.error("…")` etc. without prop drilling.
 *
 * Queue cap: 5 concurrent toasts; oldest drops first.
 * Default auto-dismiss: 8 seconds.
 * `persist: true` survives the auto-dismiss window — operator must
 * click the close-X to remove (used for kill-switch + breaker fires).
 */
export type ToastTone = "info" | "success" | "warn" | "error";

/** P.41.C N5 — optional fix-this context attached to a toast.
 * When set on an `error` toast, ToastSystem renders a 🤖 Fix this
 * button that opens the support drawer pre-filled with the context.
 */
export interface ToastFixContext {
  source: "panel-error" | "toast" | "data-health" | "audit-anomaly" | "manual";
  endpoint?: string;
  status?: number;
  message?: string;
}

export interface ToastEntry {
  id: number;
  tone: ToastTone;
  message: string;
  persist: boolean;
  createdAt: number;
  fixContext?: ToastFixContext;
  key?: string;
}

interface ToastOptions {
  persist?: boolean;
  fixContext?: ToastFixContext;
  /** Replace a showing toast with the same key instead of adding another. */
  key?: string;
}

const MAX_ACTIVE = 5;

let nextId = 1;
let queue: ToastEntry[] = [];
const listeners = new Set<(q: ToastEntry[]) => void>();

function emit() {
  const snapshot = queue.slice();
  for (const l of listeners) {
    try {
      l(snapshot);
    } catch (e) {
      // P.38 F7: surface subscriber errors in dev so a render fault
      // inside ToastSystem doesn't silently corrupt downstream state.
      if (import.meta.env.DEV) {
        // eslint-disable-next-line no-console
        console.warn("[toast] subscriber error:", e);
      }
    }
  }
}

function push(tone: ToastTone, message: string, opts: ToastOptions = {}): number {
  const id = nextId++;
  const entry: ToastEntry = {
    id,
    tone,
    message,
    persist: !!opts.persist,
    createdAt: Date.now(),
    fixContext: opts.fixContext,
    key: opts.key,
  };
  // A toast with a showing toast's key replaces it and becomes the newest:
  // eviction (oldest first) and Esc (newest first) go by position, so a
  // replacement left in the old slot was the first one evicted.
  const rest = opts.key ? queue.filter((e) => e.key !== opts.key) : queue;
  queue = [...rest, entry];
  // Cap at MAX_ACTIVE. Drop, oldest first: a non-persistent toast, then an
  // unkeyed persistent one (e.g. a repeated error), and only then a keyed
  // persistent one (the kill and breaker toasts). The toast being pushed is
  // never the one dropped, or it would vanish before it was shown.
  while (queue.length > MAX_ACTIVE) {
    let drop = queue.findIndex((e) => !e.persist && e.id !== id);
    if (drop < 0) drop = queue.findIndex((e) => !e.key && e.id !== id);
    if (drop < 0) drop = queue.findIndex((e) => e.id !== id);
    queue = [...queue.slice(0, drop), ...queue.slice(drop + 1)];
  }
  emit();
  return id;
}

function dismiss(id: number) {
  queue = queue.filter((e) => e.id !== id);
  emit();
}

function dismissAll() {
  queue = [];
  emit();
}

function subscribe(fn: (q: ToastEntry[]) => void): () => void {
  listeners.add(fn);
  // Immediately invoke with current state so the subscriber renders.
  try {
    fn(queue.slice());
  } catch {
    /* swallow */
  }
  return () => {
    listeners.delete(fn);
  };
}

export const toast = {
  info: (message: string, opts?: ToastOptions) => push("info", message, opts),
  success: (message: string, opts?: ToastOptions) => push("success", message, opts),
  warn: (message: string, opts?: ToastOptions) => push("warn", message, opts),
  error: (message: string, opts?: ToastOptions) => push("error", message, opts),
  dismiss,
  dismissAll,
  subscribe,
  /** Test-only: snapshot the current queue. */
  _peek: (): ToastEntry[] => queue.slice(),
  /** Test-only: reset state between tests. */
  _reset: () => {
    queue = [];
    nextId = 1;
    listeners.clear();
  },
};

/** React hook — subscribes a component to the toast queue. */
import { useEffect, useState } from "react";

export function useToasts(): ToastEntry[] {
  const [items, setItems] = useState<ToastEntry[]>(() => queue.slice());
  useEffect(() => {
    return subscribe(setItems);
  }, []);
  return items;
}
