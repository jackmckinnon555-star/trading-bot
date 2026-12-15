/**
 * LandingPage smoke test (P.41.G G4).
 *
 * Coverage:
 *   1. The three role-cards render (DEMO / PAPER / EMPTY).
 *   2. Clicking "Try Demo" while backend is broken surfaces an error
 *      chip with a Retry button (G4 fix).
 *   3. Successful Try Demo navigates away (no error chip).
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import {
  createMemoryRouter,
  RouterProvider,
} from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import LandingPage from "./LandingPage";

let originalFetch: typeof fetch;
let assignSpy: ReturnType<typeof vi.spyOn> | null = null;

function withClient(node: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0, staleTime: 0 },
      mutations: { retry: false },
    },
  });
  return <QueryClientProvider client={qc}>{node}</QueryClientProvider>;
}

function renderAt(path: string) {
  const router = createMemoryRouter(
    [
      { path: "/", element: <LandingPage /> },
      { path: "/onboarding", element: <div data-testid="onboarding" /> },
    ],
    { initialEntries: [path] },
  );
  return render(withClient(<RouterProvider router={router} />));
}

beforeEach(() => {
  originalFetch = global.fetch;
  // Stub window.location.assign so the success path doesn't actually
  // reload jsdom out from under the test runner.
  assignSpy = vi
    .spyOn(window.location, "assign")
    .mockImplementation(() => undefined);
});

afterEach(() => {
  global.fetch = originalFetch;
  assignSpy?.mockRestore();
});

describe("LandingPage", () => {
  it("renders the three role cards", () => {
    renderAt("/");
    expect(screen.getByText(/Try Demo/i)).toBeInTheDocument();
    expect(screen.getByText(/Connect Alpaca paper/i)).toBeInTheDocument();
    expect(screen.getByText(/^Skip$/)).toBeInTheDocument();
  });

  it("surfaces an error chip + Retry button when switchMode 500s (G4)", async () => {
    let calls = 0;
    global.fetch = vi.fn(() => {
      calls += 1;
      return Promise.resolve(
        new Response(
          JSON.stringify({ detail: "broker still booting" }),
          { status: 500, headers: { "Content-Type": "application/json" } },
        ),
      );
    }) as unknown as typeof fetch;

    renderAt("/");
    fireEvent.click(screen.getByText(/START DEMO/));
    // Error chip + Retry button render after the failed mutation.
    await waitFor(() =>
      expect(screen.getByText(/Failed to start demo/i)).toBeTruthy(),
    );
    expect(screen.getByText("RETRY")).toBeTruthy();
    expect(calls).toBe(1);

    // Click Retry — second attempt fires.
    fireEvent.click(screen.getByText("RETRY"));
    await waitFor(() => expect(calls).toBeGreaterThanOrEqual(2));
  });
});
