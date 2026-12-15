/**
 * useOptimizerState — pulls /api/optimizer/state.
 * Pattern A: OPTIMIZER WS topic invalidates this key.
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { OptimizerState } from "../../types/api";

export const OPTIMIZER_STATE_KEY = ["optimizer", "state"] as const;

export function useOptimizerState() {
  return useQuery({
    queryKey: OPTIMIZER_STATE_KEY,
    queryFn: () => api.get<OptimizerState>("/api/optimizer/state"),
    staleTime: Infinity,
    retry: 1,
  });
}
