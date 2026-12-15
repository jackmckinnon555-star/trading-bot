/**
 * Route table — single-page after P.19.
 *
 * Every operator surface lives on `/` (the Dashboard). Drawers in
 * AppFrame replace the old multi-page navigation. Old paths
 * (/paper, /sectors, /stepper, /logs, /simulator, /strategies,
 * /settings, /onboarding, /landing) all redirect to `/` so any
 * stale bookmarks land somewhere working.
 */
import { lazy, Suspense } from "react";
import { createBrowserRouter, Navigate } from "react-router-dom";
import { AppFrame } from "./components/chrome/AppFrame";

const Dashboard = lazy(() => import("./pages/Dashboard"));
const StrategyDetailPage = lazy(() => import("./pages/StrategyDetailPage"));
const StrategyComparePage = lazy(() => import("./pages/StrategyComparePage"));
const BaselineReportsPage = lazy(() => import("./pages/BaselineReportsPage"));

function PageFallback() {
  return (
    <div
      style={{
        padding: "var(--sp-6)",
        color: "var(--text-tertiary)",
        fontSize: "var(--fs-xs)",
        letterSpacing: "0.08em",
        textTransform: "uppercase",
      }}
    >
      Booting bot…
    </div>
  );
}

export const router = createBrowserRouter([
  {
    path: "/",
    element: <AppFrame />,
    children: [
      {
        index: true,
        element: (
          <Suspense fallback={<PageFallback />}>
            <Dashboard />
          </Suspense>
        ),
      },
      // P.37 §B3 — per-strategy deep-link route. Mounted ABOVE the
      // legacy redirects so /strategy/MOMENTUM_DEMO resolves before
      // the wildcard catchall.
      {
        path: "strategy/:id",
        element: (
          <Suspense fallback={<PageFallback />}>
            <StrategyDetailPage />
          </Suspense>
        ),
      },
      // P.41.E E6 — side-by-side strategy comparison.
      // ?a=MOMENTUM_V2&b=CALENDAR_SEASONALITY&window=1m
      {
        path: "strategies/compare",
        element: (
          <Suspense fallback={<PageFallback />}>
            <StrategyComparePage />
          </Suspense>
        ),
      },
      // P.41.H.D — BASELINE weekly reports.
      {
        path: "baseline",
        element: (
          <Suspense fallback={<PageFallback />}>
            <BaselineReportsPage />
          </Suspense>
        ),
      },

      // Legacy paths — redirect to the single-page dashboard.
      { path: "paper", element: <Navigate to="/" replace /> },
      { path: "strategies", element: <Navigate to="/" replace /> },
      { path: "sectors", element: <Navigate to="/" replace /> },
      { path: "stepper", element: <Navigate to="/" replace /> },
      { path: "logs", element: <Navigate to="/" replace /> },
      { path: "simulator", element: <Navigate to="/" replace /> },
      { path: "settings", element: <Navigate to="/" replace /> },
      { path: "onboarding", element: <Navigate to="/" replace /> },
      { path: "landing", element: <Navigate to="/" replace /> },
      { path: "*", element: <Navigate to="/" replace /> },
    ],
  },
]);
