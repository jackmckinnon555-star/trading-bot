/**
 * CacheStats — one-liner showing daily/quote cache freshness.
 * Polls /api/cache every 30 seconds.
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "../../lib/api";

interface Stats {
  active: number;
  expired: number;
  hit_pct: number;
}

export function CacheStats() {
  const { data } = useQuery<Stats>({
    queryKey: ["cache"],
    queryFn: () => api.get<Stats>("/api/cache"),
    refetchInterval: 30_000,
    staleTime: 25_000,
  });
  if (!data) return null;
  return (
    <span
      style={{
        fontSize: "var(--fs-xs)",
        color: "var(--text-tertiary)",
        letterSpacing: "0.04em",
      }}
    >
      cache {data.active} active · {data.expired} exp · {data.hit_pct.toFixed(0)}% hit
    </span>
  );
}
