/**
 * useHeaderPnlWiring (P.99) — keeps every P&L headline in step with the
 * engine, not only with its poll.
 *
 * Mounted once in AppFrame, so the classic dashboard, the instrument view
 * and every other route get it. Before this, the refresh lived only in
 * useDashboardWiring, which the instrument view mounts but the classic
 * dashboard (with its own older WS wiring) never did — so in the default
 * view a close waited up to a minute to reach the header's daily bars.
 *
 * TRADES and EQUITY frames refresh: the account snapshot (this system's
 * total and today), the daily bars, the equity curves and today's summary.
 */
import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { subscribeFrames } from "../ws";
import { ACCOUNT_KEY } from "./useAccount";

/** Query keys (prefixes) every P&L headline reads. */
export const HEADER_PNL_KEYS: ReadonlyArray<readonly unknown[]> = [
  ACCOUNT_KEY,
  ["own-daily-pnl"],
  ["equity-curve"],
  ["summary", "today"],
];

export function useHeaderPnlWiring(): void {
  const qc = useQueryClient();

  useEffect(() => {
    return subscribeFrames((frame) => {
      if (frame.topic !== "TRADES" && frame.topic !== "EQUITY") return;
      // No seq dedupe: the backend's per-topic seq starts again at 1 after
      // a restart and a reconnect replays nothing, so dropping frames with
      // a lower seq only stopped the refresh. A repeated invalidation is
      // harmless (react-query dedupes in-flight refetches).
      for (const queryKey of HEADER_PNL_KEYS) {
        qc.invalidateQueries({ queryKey: [...queryKey] });
      }
    });
  }, [qc]);
}
