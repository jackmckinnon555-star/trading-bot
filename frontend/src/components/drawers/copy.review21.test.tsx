/**
 * P.103 (G4) — operator copy that described the controls wrongly.
 *
 * - KILL: the confirm dialog and the Help drawer said "Cancels ALL open orders
 *   and CLOSES every position"; the kill acts on this app's own book in the
 *   current mode. (P.103 round 22: no longer "manual orders and shares are
 *   left alone" — a refused close can cancel a manual order on that symbol;
 *   the pins below follow the corrected wording.)
 * - The live-trading lock: seven gates since P.100 (the engine kill switch),
 *   not six.
 * - "Test all connections" skipped ntfy, the phone channel the LIVE arming
 *   gate is most often verified with.
 *
 * Every test fails on the pre-P.103 components.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { HelpDrawer } from "./HelpDrawer";
import { SettingsDrawer } from "./SettingsDrawer";
import { AppFrame } from "../chrome/AppFrame";
import { __resetStoreForTests } from "../../lib/store";
import { __resetWsForTests } from "../../lib/ws";

let originalFetch: typeof fetch;
let posts: string[] = [];

beforeEach(() => {
  originalFetch = global.fetch;
  posts = [];
  global.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    if (init?.method === "POST") {
      posts.push(url);
      return Promise.resolve(
        new Response(
          JSON.stringify({ ok: true, status: "OK", detail: "ok", latency_ms: 1 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    }
    return Promise.reject(new Error("not mocked in copy.review21 test"));
  }) as unknown as typeof fetch;
});
afterEach(() => {
  global.fetch = originalFetch;
  vi.clearAllMocks();
});

function openSafety() {
  render(<HelpDrawer open={true} onClose={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: /safety controls/i }));
}

describe("HelpDrawer — kill and lock copy", () => {
  it("the KILL row says it acts on this app's own orders and positions", () => {
    openSafety();
    const kill = screen.getByText(/Hotkey Ctrl\+Shift\+K/).textContent ?? "";
    expect(kill).not.toMatch(/ALL open orders/);
    expect(kill).not.toMatch(/every position/);
    expect(kill).toMatch(/this app placed/);
    expect(kill).toMatch(/a manual\s+one included/);
    expect(kill).not.toMatch(/left alone/);
  });

  it("the live-trading lock row lists seven gates", () => {
    openSafety();
    const lock = screen.getByText(/Live trading requires/).textContent ?? "";
    expect(lock).toMatch(/\(7\) the engine's kill switch not engaged/);
    expect(lock).toMatch(/ALL SEVEN are re-checked/);
    expect(lock).not.toMatch(/ALL SIX/);
  });
});

describe("AppFrame — the kill confirm dialog", () => {
  it("says the kill acts on this app's own book", async () => {
    __resetStoreForTests();
    __resetWsForTests();
    global.fetch = vi.fn(() =>
      Promise.resolve(
        new Response(JSON.stringify({}), {
          status: 200, headers: { "Content-Type": "application/json" },
        }),
      ),
    ) as unknown as typeof fetch;
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/"]}>
          <Routes>
            <Route element={<AppFrame />}>
              <Route index element={<div>HOME</div>} />
            </Route>
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    window.dispatchEvent(
      new KeyboardEvent("keydown", { key: "K", ctrlKey: true, shiftKey: true, bubbles: true }),
    );
    await waitFor(() => expect(screen.getByText("Engage kill switch?")).toBeTruthy());
    expect(screen.queryByText(/Cancels ALL open orders/)).toBeNull();
    expect(screen.getByText(/a manual one included/)).toBeTruthy();
  });
});

describe("SettingsDrawer — Test all connections", () => {
  it("tests the ntfy push too", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <SettingsDrawer open={true} onClose={() => {}} />
        </QueryClientProvider>
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByRole("button", { name: /Test all connections/i }));
    await waitFor(() =>
      expect(posts.some((u) => u.endsWith("/api/settings/credentials/test/ntfy"))).toBe(true),
    );
    expect(posts.filter((u) => u.includes("/credentials/test/"))).toHaveLength(7);
  });
});
