/**
 * P.103 (G4) — after connecting LIVE, the toast points at Strategy Lab.
 *
 * It said "enable each one from the Go LIVE panel", but the Go LIVE panel
 * has no per-strategy switch: arming a strategy for real money is in
 * Strategy Lab (EnableStrategyConfirm), and every real-money order also needs
 * the day armed ("Arm for today" in the Go LIVE panel).
 *
 * Fails on the pre-P.103 ModeSwitcher.tsx.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { ModeSwitcher } from "./ModeSwitcher";
import { toast } from "../../lib/toast";

let originalFetch: typeof fetch;

beforeEach(() => {
  originalFetch = global.fetch;
  toast._reset();
  global.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const body =
      init?.method === "POST" && url.includes("/api/mode/live")
        ? { ok: true, new_mode: "LIVE" }
        : url.includes("/api/baseline/state")
          ? { enabled: false, books: [], tick_count: 0 }
          : url.includes("/api/mode")
            ? {
                current: "PAPER", persisted: "PAPER", can_demo: true,
                can_paper: true, can_live: true, blockers: { live: [] },
                broker: "alpaca",
              }
            : {};
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status: 200, headers: { "Content-Type": "application/json" },
      }),
    );
  }) as unknown as typeof fetch;
});
afterEach(() => {
  global.fetch = originalFetch;
  vi.clearAllMocks();
});

describe("ModeSwitcher — connected to LIVE", () => {
  it("points at Strategy Lab to arm, and at 'Arm for today' for orders", async () => {
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 0, staleTime: 0 } },
    });
    render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <ModeSwitcher />
        </QueryClientProvider>
      </MemoryRouter>,
    );
    fireEvent.click(await screen.findByRole("button", { name: /mode:.*paper/i }));
    const live = await screen.findByTestId("mode-option-live");
    await waitFor(() => expect(live).not.toBeDisabled());
    fireEvent.click(live);
    fireEvent.change(await screen.findByTestId("confirm-typed-input"), {
      target: { value: "LIVE" },
    });
    const confirm = screen.getByTestId("confirm-modal-confirm");
    await waitFor(() => expect(confirm).not.toBeDisabled());
    fireEvent.click(confirm);
    await waitFor(() =>
      expect(toast._peek().some((t) => t.message.includes("LIVE account"))).toBe(true),
    );
    const msg = toast._peek().find((t) => t.message.includes("LIVE account"))?.message ?? "";
    expect(msg).toContain("Strategy Lab");
    expect(msg).toContain("Arm for today");
    expect(msg).not.toContain("enable each one from the Go LIVE panel");
  });
});
