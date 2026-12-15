/**
 * useWsConnection — React hook that ref-counts the WS singleton.
 *
 * StrictMode-safe: each mount calls `acquireWsConnection()` and the matching
 * unmount calls the returned release function. Two parallel mounts keep the
 * same socket open (refCount=2) and only the final release closes it.
 */
import { useEffect } from "react";
import { acquireWsConnection } from "../ws";
import { bindStoreToWs } from "../store";
import type { Topic } from "../../types/ws";

export function useWsConnection(topics?: Topic[]): void {
  useEffect(() => {
    const cleanup = bindStoreToWs(acquireWsConnection, topics);
    return cleanup;
    // topics is intentionally a stable reference at the call-site (use
    // useMemo in the caller for dynamic topic lists).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
}
