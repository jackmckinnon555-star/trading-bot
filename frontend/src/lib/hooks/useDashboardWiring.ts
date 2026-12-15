/**
 * useDashboardWiring (P.94) — the non-visual machinery both dashboard
 * shells need.
 *
 * Extracted verbatim from Dashboard.tsx so the classic shell and the
 * instrument shell share ONE copy: a per-topic monotonic seq dedupe over
 * WS frames, the topic → query-key invalidation map, the toast bridge for
 * critical audit actions, the `tra:open-trade-modal` listener, and the
 * fetch-by-id used by "→ Why" contributor links.
 *
 * Duplicating this was the alternative, and it is exactly the kind of
 * drift that produced the bug fixed below.
 */
import { useCallback, useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { api } from "../api";
import { subscribeFrames } from "../ws";
import type { Trade } from "../../types/api";

export interface DashboardWiring {
  selectedTrade: Trade | null;
  setSelectedTrade: (t: Trade | null) => void;
  onSelectContributor: (id: number) => Promise<void>;
}

export function useDashboardWiring(): DashboardWiring {
  const [selectedTrade, setSelectedTrade] = useState<Trade | null>(null);
  const qc = useQueryClient();

  // P.36 — let any descendant open the trade modal by dispatching a
  // CustomEvent. QuickRundown's candle tiles use this to deep-link to
  // the most-recent trade for the symbol.
  useEffect(() => {
    function onOpenTrade(e: Event) {
      const t = (e as CustomEvent<Trade>).detail;
      if (t && typeof t === "object") setSelectedTrade(t);
    }
    window.addEventListener("tra:open-trade-modal", onOpenTrade);
    return () =>
      window.removeEventListener("tra:open-trade-modal", onOpenTrade);
  }, []);

  // No per-topic seq dedupe: the backend never replays frames, and its
  // counters restart at 1 after a restart, so "seq <= last seen" only ever
  // dropped new frames (a repeated invalidation is harmless anyway).
  useEffect(() => {
    const off = subscribeFrames((frame) => {
      if (frame.topic === "TRADES") {
        qc.invalidateQueries({ queryKey: ["trades"] });
        qc.invalidateQueries({ queryKey: ["active-symbols"] });
        qc.invalidateQueries({ queryKey: ["analytics", "attribution"] });
        qc.invalidateQueries({ queryKey: ["learning"] });
        // P.99 — the account snapshot, daily bars, equity curves and today's
        // summary are refreshed app-wide by useHeaderPnlWiring (AppFrame),
        // so both dashboard shells get them without doing it twice.
      } else if (frame.topic === "KPI") {
        qc.invalidateQueries({ queryKey: ["kpis"] });
      } else if (frame.topic === "EQUITY") {
        qc.invalidateQueries({ queryKey: ["kpis"] });
        // The legacy key, for any consumer still on it. The equity curves
        // (["equity-curve", …]) and the account figures are refreshed by
        // useHeaderPnlWiring — P.94 found this frame reaching neither.
        qc.invalidateQueries({ queryKey: ["equity"] });
      } else if (frame.topic === "REGIME") {
        qc.invalidateQueries({ queryKey: ["analytics", "stats"] });
      } else if (frame.topic === "POSITIONS") {
        qc.invalidateQueries({ queryKey: ["trades"] });
      } else if (frame.topic === "OPTIMIZER") {
        qc.invalidateQueries({ queryKey: ["optimizer"] });
      } else if (frame.topic === "EVOLUTION") {
        qc.invalidateQueries({ queryKey: ["algo-lab"] });
      } else if (frame.topic === "HEATMAP") {
        qc.invalidateQueries({ queryKey: ["sectors"] });
      } else if (frame.topic === "OVERRIDES") {
        qc.invalidateQueries({ queryKey: ["training"] });
      } else if (frame.topic === "SIMULATOR") {
        qc.invalidateQueries({ queryKey: ["simulator"] });
      } else if (frame.topic === "COUNTERFACTUAL") {
        qc.invalidateQueries({ queryKey: ["counterfactual"] });
        qc.invalidateQueries({ queryKey: ["learning"] });
      } else if (frame.topic === "LIFECYCLE") {
        qc.invalidateQueries({ queryKey: ["learning"] });
        qc.invalidateQueries({ queryKey: ["strategies"] });
      } else if (frame.topic === "FREEZE") {
        qc.invalidateQueries({ queryKey: ["learning", "freeze-windows"] });
      }

      // Kill-switch and breaker toasts are shown app-wide by
      // useCriticalToastWiring (AppFrame).
    });
    return off;
  }, [qc]);

  // P.25 — "→ Why" on a top-contributor row. The trade may not be in any
  // local list cache, so go to the single-trade endpoint directly.
  const onSelectContributor = useCallback(async (id: number) => {
    try {
      const t = await api.get<Trade>(`/api/trades/${id}`);
      setSelectedTrade(t);
    } catch {
      /* swallow — endpoint may 404 for reconciled-only trades */
    }
  }, []);

  return { selectedTrade, setSelectedTrade, onSelectContributor };
}
