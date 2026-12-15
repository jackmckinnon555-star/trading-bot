/**
 * Single QueryClient instance shared by the whole app.
 *
 * Live data (per plan §7) uses `staleTime: Infinity` on the corresponding
 * useQuery key — REST hydrates once and the WebSocket owns updates after.
 * Defaults below are conservative for the rest of the data.
 */
import { QueryClient } from "@tanstack/react-query";

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // 30s default — overridden to Infinity on live keys.
      staleTime: 30_000,
      gcTime: 5 * 60_000,
      retry: (failureCount, error) => {
        // Don't retry 4xx (client error) — only 5xx and network failures.
        if (error instanceof Error && /API 4\d\d/.test(error.message)) {
          return false;
        }
        return failureCount < 2;
      },
      refetchOnWindowFocus: false,
    },
    mutations: {
      retry: 0,
    },
  },
});
