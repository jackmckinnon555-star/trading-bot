/**
 * P.101 review 6 (unverified#0) — once /api/mode has failed on this page,
 * nothing refetches it by itself. The error state now offers a Retry button
 * that refetches the mode, and a successful retry loads the strategy's
 * trades.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { Suspense } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import StrategyDetailPage from "./StrategyDetailPage";

function withClient(node: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return <QueryClientProvider client={qc}>{node}</QueryClientProvider>;
}

function renderAt(path: string) {
  const router = createMemoryRouter(
    [
      {
        path: "/strategy/:id",
        element: (
          <Suspense fallback="loading…">
            <StrategyDetailPage />
          </Suspense>
        ),
      },
      { path: "/", element: <div data-testid="dashboard">DASHBOARD</div> },
    ],
    { initialEntries: [path] },
  );
  return render(withClient(<RouterProvider router={router} />));
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function urlOf(input: RequestInfo | URL) {
  return typeof input === "string" ? input : input.toString();
}

describe("StrategyDetailPage mode retry (review 6)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("a failed mode request offers Retry, and a retry that succeeds loads the trades (review 6 unverified#0)", async () => {
    let modeCalls = 0;
    let releaseMode: (() => void) | null = null;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = urlOf(input);
      if (url.includes("/api/mode")) {
        modeCalls += 1;
        if (modeCalls === 1) return json({}, 500);
        // The retry stays in flight until the test releases it.
        await new Promise<void>((resolve) => {
          releaseMode = resolve;
        });
        return json({ current: "PAPER" });
      }
      if (url.includes("/api/trades")) return json([]);
      return json({});
    });
    vi.stubGlobal("fetch", fetchMock);

    renderAt("/strategy/MOMENTUM_DEMO");
    expect(
      await screen.findByText(/Couldn't load the running mode/i, {}, { timeout: 4000 }),
    ).toBeInTheDocument();
    const retry = screen.getByRole("button", { name: "Retry" });
    expect(retry).not.toBeDisabled();
    expect(modeCalls).toBe(1);

    fireEvent.click(retry);

    // The click refetched the mode. With no cached mode, TanStack Query puts
    // the query back to pending while it runs, so the page shows its loading
    // state (not the error) until the retry answers.
    await waitFor(() => expect(modeCalls).toBe(2));
    expect(await screen.findByText(/Loading this strategy's trades/i)).toBeInTheDocument();
    expect(screen.queryByText(/Couldn't load the running mode/i)).toBeNull();

    releaseMode!();

    expect(
      await screen.findByText(/No trades for this strategy yet in PAPER/i, {}, { timeout: 4000 }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Couldn't load the running mode/i)).toBeNull();
    expect(screen.queryByRole("button", { name: /Retry/ })).toBeNull();
    const tradeUrls = fetchMock.mock.calls
      .map((c) => urlOf(c[0]))
      .filter((u) => u.includes("/api/trades"));
    expect(
      tradeUrls.some((u) => u.includes("strategy=MOMENTUM_DEMO") && u.includes("source=PAPER")),
    ).toBe(true);
  });

  it("a retry that fails again keeps the error and the Retry button (review 6 unverified#0)", async () => {
    let modeCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = urlOf(input);
      if (url.includes("/api/mode")) {
        modeCalls += 1;
        return json({}, 500);
      }
      return json(url.includes("/api/trades") ? [] : {});
    });
    vi.stubGlobal("fetch", fetchMock);

    renderAt("/strategy/MOMENTUM_DEMO");
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }, { timeout: 4000 }));

    await waitFor(() => expect(modeCalls).toBe(2));
    expect(await screen.findByRole("button", { name: "Retry" })).not.toBeDisabled();
    expect(screen.getByText(/Couldn't load the running mode/i)).toBeInTheDocument();
    expect(fetchMock.mock.calls.map((c) => urlOf(c[0])).some((u) => u.includes("/api/trades"))).toBe(false);
  });

  it("while a retry is in flight the page shows its loading state with no Retry button, and a failed retry brings back a plain enabled Retry (review 7 C8)", async () => {
    let modeCalls = 0;
    const held: { release: (() => void) | null } = { release: null };
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = urlOf(input);
      if (url.includes("/api/mode")) {
        modeCalls += 1;
        if (modeCalls === 2) {
          // The retry stays in flight until the test releases it, then fails.
          await new Promise<void>((resolve) => {
            held.release = resolve;
          });
        }
        return json({}, 500);
      }
      return json(url.includes("/api/trades") ? [] : {});
    });
    vi.stubGlobal("fetch", fetchMock);
    const tradeRequests = () =>
      fetchMock.mock.calls.map((c) => urlOf(c[0])).filter((u) => u.includes("/api/trades"));

    renderAt("/strategy/MOMENTUM_DEMO");
    const first = await screen.findByRole("button", { name: "Retry" }, { timeout: 4000 });
    expect(first).not.toBeDisabled();
    expect(screen.getByText("ERROR")).toBeInTheDocument();
    fireEvent.click(first);

    // In flight: the error block, and the button inside it, is unmounted.
    // There is no disabled or "Retrying…" state to show.
    await waitFor(() => expect(held.release).not.toBeNull());
    expect(modeCalls).toBe(2);
    expect(await screen.findByText(/Loading this strategy's trades/i)).toBeInTheDocument();
    expect(screen.getByText("LOADING")).toBeInTheDocument();
    expect(screen.queryByText("ERROR")).toBeNull();
    expect(screen.queryByText(/Couldn't load the running mode/i)).toBeNull();
    expect(screen.queryByRole("button", { name: /Retr/i })).toBeNull();
    expect(screen.queryByText(/Retrying/i)).toBeNull();
    expect(tradeRequests()).toEqual([]);

    held.release!();

    // Failed: the same plain, enabled Retry comes back with the error.
    const again = await screen.findByRole("button", { name: "Retry" }, { timeout: 4000 });
    expect(again).not.toBeDisabled();
    expect(again.textContent).toBe("Retry");
    expect(screen.queryByText(/Retrying/i)).toBeNull();
    expect(screen.getByText(/Couldn't load the running mode/i)).toBeInTheDocument();
    expect(screen.getByText("ERROR")).toBeInTheDocument();
    expect(screen.queryByText("LOADING")).toBeNull();
    expect(tradeRequests()).toEqual([]);
    expect(modeCalls).toBe(2);

    // And it still works: another click fires another mode request.
    fireEvent.click(again);
    await waitFor(() => expect(modeCalls).toBe(3));
    expect(await screen.findByRole("button", { name: "Retry" })).not.toBeDisabled();
    expect(tradeRequests()).toEqual([]);
  });
});
