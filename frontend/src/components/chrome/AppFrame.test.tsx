/**
 * AppFrame smoke test — single-page shell (P.19).
 *
 * The 8-link nav is gone; the header now carries logo + ModeSwitcher +
 * connection chips + P&L + drawer-trigger icons. We don't navigate in
 * this test (drawer behavior is covered by Playwright e2e); the smoke
 * just confirms the shell renders without throwing.
 */
import { describe, expect, it, beforeEach, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AppFrame } from "./AppFrame";
import { __resetStoreForTests } from "../../lib/store";
import { __resetWsForTests } from "../../lib/ws";

beforeEach(() => {
  __resetStoreForTests();
  __resetWsForTests();
  // Suppress fetch noise from the hooks the shell instantiates.
  global.fetch = vi.fn(() =>
    Promise.resolve(
      new Response(JSON.stringify({}), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  ) as unknown as typeof fetch;
});

function TestApp() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/"]}>
        <Routes>
          <Route element={<AppFrame />}>
            <Route index element={<div>HOME</div>} />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("AppFrame", () => {
  it("renders the brand and mounts the dashboard outlet", () => {
    render(<TestApp />);
    expect(screen.getByText("TRA TRADING")).toBeInTheDocument();
    expect(screen.getByText("HOME")).toBeInTheDocument();
  });

  // P.72 — the BrandMark logo renders in the header next to the wordmark.
  it("renders the BrandMark logo in the header", () => {
    render(<TestApp />);
    expect(
      screen.getByRole("img", { name: "TRA Trading logo" }),
    ).toBeInTheDocument();
  });

  // P.106 — the six always-on connection chips (WS + 4 providers + DATA)
  // collapsed into one aggregate chip; the individual rows moved into its
  // popover. The header shows the aggregate.
  it("renders the connections chip", () => {
    render(<TestApp />);
    expect(screen.getByTestId("connections-chip")).toBeInTheDocument();
  });

  it("renders the three drawer trigger buttons", () => {
    render(<TestApp />);
    expect(screen.getByTitle(/Settings/)).toBeInTheDocument();
    expect(screen.getByTitle(/Strategy Lab/)).toBeInTheDocument();
    expect(screen.getByTitle(/Audit log/)).toBeInTheDocument();
  });

  // P.41.N — drawer button tooltips show the migrated
  // Ctrl+Shift+letter bindings, not the old bare letters.
  it("drawer button tooltips show Ctrl+Shift+ hotkeys", () => {
    render(<TestApp />);
    const settings = screen.getByTitle(/Settings/);
    expect(settings.getAttribute("title")).toContain("Ctrl+Shift+S");
    expect(
      screen.getByTitle(/Strategy Lab/).getAttribute("title"),
    ).toContain("Ctrl+Shift+L");
    // No bare-letter tooltip like "Settings (S)" should remain.
    expect(settings.getAttribute("title")).not.toMatch(/\(S\)$/);
  });

  // ── P.96 A — the header Reports destination ──

  it("renders the Reports button with its hotkey tooltip", () => {
    render(<TestApp />);
    const btn = screen.getByTitle(/Reports/);
    expect(btn).toBeInTheDocument();
    expect(btn.getAttribute("title")).toContain("Ctrl+Shift+O");
  });

  it("clicking the Reports button opens the reports drawer", () => {
    render(<TestApp />);
    fireEvent.click(screen.getByTitle(/Reports/));
    expect(screen.getByText("REPORTS")).toBeInTheDocument();
  });

  it("a tra:open-drawer event with detail 'reports' opens it (the five-place wiring)", () => {
    // This is the case that catches a missed allowlist entry: the button
    // can work while the CustomEvent / deep-link path silently ignores
    // the new kind (the drift the existing "support" kind exhibited).
    render(<TestApp />);
    fireEvent(
      window,
      new CustomEvent("tra:open-drawer", { detail: "reports" }),
    );
    expect(screen.getByText("REPORTS")).toBeInTheDocument();
  });
});
