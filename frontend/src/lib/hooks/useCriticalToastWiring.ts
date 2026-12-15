/**
 * Critical toasts (kill switch, daily-loss breaker) on every route.
 *
 * Mounted once in AppFrame. It used to live inside the two dashboard shells,
 * so an automated kill while you were on a strategy or baseline page showed
 * nothing. There is deliberately no per-topic `seq` dedupe: the backend never
 * replays frames, and its counters restart at 1 after a restart, so a
 * "seen this seq" check only ever hid new alerts.
 */
import { useEffect } from "react";
import { criticalToastForFrame } from "../criticalToasts";
import { toast } from "../toast";
import { subscribeFrames } from "../ws";

export function useCriticalToastWiring(): void {
  useEffect(
    () =>
      subscribeFrames((frame) => {
        const t = criticalToastForFrame(frame.topic, frame.payload);
        if (t) toast[t.tone](t.message, { persist: t.persist, key: t.key });
      }),
    [],
  );
}
