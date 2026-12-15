/**
 * QuitAppPanel (P.78.A2) — the in-app "Quit TRA Trading" control.
 *
 * Pins the contract: the panel states plainly that closing the window does
 * NOT stop the bot (the tray hint), the quit is confirm-gated, and the
 * confirm posts {"confirm":"QUIT"} to /api/control/shutdown — the same
 * lever the tray flips. PAPER/LIVE modes warn that open positions go
 * unmanaged until relaunch.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

let currentMode = "DEMO";
const postMock = vi.fn();

vi.mock("../../lib/hooks/useMode", () => ({
  useMode: () => ({ data: { current: currentMode } }),
}));

vi.mock("../../lib/api", () => ({
  api: {
    post: (...args: unknown[]) => postMock(...args),
  },
}));

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { QuitAppPanel } from "./QuitAppPanel";

function renderPanel() {
  const qc = new QueryClient({
    defaultOptions: { mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <QuitAppPanel />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  currentMode = "DEMO";
  postMock.mockReset();
  postMock.mockResolvedValue({ status: "shutting_down", ok: true });
});

describe("QuitAppPanel", () => {
  it("states the tray behavior (closing the window does not stop the bot)", () => {
    renderPanel();
    expect(
      screen.getByText(/keeps running in the system tray/i),
    ).toBeInTheDocument();
  });

  it("confirm-gates the quit and posts confirm=QUIT to the shutdown endpoint", async () => {
    renderPanel();
    fireEvent.click(
      screen.getByRole("button", { name: /quit tra trading/i }),
    );
    // Confirm dialog is up; nothing posted yet.
    expect(postMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /^quit$/i }));
    // Terminal success message replaces the control (mutation resolves on a
    // microtask — await the UI before asserting the call).
    expect(
      await screen.findByText(/has quit/i),
    ).toBeInTheDocument();
    expect(postMock).toHaveBeenCalledWith("/api/control/shutdown", {
      confirm: "QUIT",
    });
  });

  it("warns about unmanaged open positions in PAPER/LIVE", () => {
    currentMode = "PAPER";
    renderPanel();
    fireEvent.click(
      screen.getByRole("button", { name: /quit tra trading/i }),
    );
    expect(
      screen.getByText(/stops managing them/i),
    ).toBeInTheDocument();
  });
});
