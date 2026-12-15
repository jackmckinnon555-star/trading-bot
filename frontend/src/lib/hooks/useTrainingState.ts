/**
 * useTrainingState — pulls /api/training/state. OVERRIDES WS invalidates.
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { TrainingState } from "../../types/api";

export const TRAINING_STATE_KEY = ["training", "state"] as const;

export function useTrainingState() {
  return useQuery({
    queryKey: TRAINING_STATE_KEY,
    queryFn: () => api.get<TrainingState>("/api/training/state"),
    staleTime: Infinity,
    retry: 1,
  });
}
