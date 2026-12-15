/**
 * App — top-level providers (QueryClient + Router).
 *
 * AppFrame inside the route tree owns the WS connection + chrome.
 * LoginGate (P.55) overlays everything when a cloud deploy demands a
 * dashboard password — inert on the local desktop app (no auth).
 */
import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "react-router-dom";
import { LoginGate } from "./components/chrome/LoginGate";
import { queryClient } from "./lib/queryClient";
import { router } from "./routes";

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
      <LoginGate />
    </QueryClientProvider>
  );
}
