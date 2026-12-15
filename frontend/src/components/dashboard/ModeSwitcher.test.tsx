/**
 * ModeSwitcher BASELINE chip (P.41.H.D).
 *
 * Coverage:
 *   1. When /api/baseline/state.enabled is false → chip is NOT rendered.
 *   2. When enabled is true → chip with text "BASELINE ON" renders + links to /baseline.
 *   3. P.91 — LIVE is DISABLED until /api/mode.can_live; picking it opens a
 *      typed-confirm modal ("LIVE"); Ctrl-K routes through the same modal;
 *      a structured 409 renders readable blockers (not "[object Object]").
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { act, render, screen, waitFor, fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { ModeSwitcher } from "./ModeSwitcher";
import { toast } from "../../lib/toast";

let originalFetch: typeof fetch;

function withProviders(node: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0, staleTime: 0 } },
  });
  return (
    <MemoryRouter>
      <QueryClientProvider client={qc}>{node}</QueryClientProvider>
    </MemoryRouter>
  );
}

function mockFetch(handler: (url: string) => unknown) {
  global.fetch = vi.fn((input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    const body = handler(url);
    return Promise.resolve(
      new Response(JSON.stringify(body ?? {}), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
  }) as unknown as typeof fetch;
}

beforeEach(() => {
  originalFetch = global.fetch;
  toast._reset();
});
afterEach(() => {
  global.fetch = originalFetch;
  vi.clearAllMocks();
});

describe("ModeSwitcher BASELINE chip", () => {
  it("hides the chip when baseline subsystem is disabled", async () => {
    mockFetch((url) => {
      if (url.includes("/api/baseline/state"))
        return { enabled: false, books: [], tick_count: 0 };
      if (url.includes("/api/mode")) return { current: "DEMO" };
      return {};
    });
    render(withProviders(<ModeSwitcher />));
    await waitFor(() => {
      expect(screen.queryByTestId("baseline-chip")).not.toBeInTheDocument();
    });
  });

  it("shows the chip when baseline subsystem is enabled", async () => {
    mockFetch((url) => {
      if (url.includes("/api/baseline/state"))
        return {
          enabled: true,
          books: [],
          tick_count: 0,
          paused_books: [],
          tracked_orders: 0,
        };
      if (url.includes("/api/mode")) return { current: "DEMO" };
      return {};
    });
    render(withProviders(<ModeSwitcher />));
    const chip = await screen.findByTestId("baseline-chip");
    expect(chip).toBeInTheDocument();
    expect(chip).toHaveTextContent(/BASELINE ON/i);
    expect(chip.getAttribute("href")).toBe("/baseline");
  });

  // P.41.L — operators reported "Demo mode, paper mode" getting cut
  // off in the header. The fix: ModeSwitcher's wrapper + button both
  // declare `flex-shrink: 0` so the parent header's flex layout never
  // compresses the chip when right-side controls run out of room.
  it("mode button has flex-shrink: 0 to prevent header clipping", async () => {
    mockFetch((url) => {
      if (url.includes("/api/baseline/state"))
        return { enabled: false, books: [], tick_count: 0 };
      if (url.includes("/api/mode")) return { current: "DEMO" };
      return {};
    });
    render(withProviders(<ModeSwitcher />));
    const button = await screen.findByRole("button", { name: /mode:.*demo/i });
    expect(button.style.flexShrink).toBe("0");
    expect(button.style.whiteSpace).toBe("nowrap");
  });

  // P.44.A — the dropdown was anchored `right: 0` and ran off the
  // left viewport edge (the ModeSwitcher sits near the top-left).
  // It must anchor `left: 0` so it opens rightward into open space.
  it("open dropdown anchors left, not right, so it is not clipped", async () => {
    mockFetch((url) => {
      if (url.includes("/api/baseline/state"))
        return { enabled: false, books: [], tick_count: 0 };
      if (url.includes("/api/mode")) return { current: "DEMO" };
      return {};
    });
    render(withProviders(<ModeSwitcher />));
    const button = await screen.findByRole("button", { name: /mode:.*demo/i });
    fireEvent.click(button);
    const listbox = await screen.findByRole("listbox");
    expect(listbox.style.left).toBe("0px");
    expect(listbox.style.right).toBe("");
  });

  // ─────────────────────────── P.91 — gated LIVE ───────────────────────────
  //
  // The LIVE option is DISABLED until /api/mode says `can_live` (the shared
  // six-gate lock's connect gates), and picking it opens a typed-confirm
  // modal ("LIVE") instead of window.confirm. A structured 409 (`{error,
  // blockers}`) renders as readable text, never "[object Object]".

  function mockModeFetch(opts: {
    canLive: boolean;
    blockers?: string[];
    livePost?: { status: number; body: unknown };
  }) {
    const posts: string[] = [];
    global.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (init?.method === "POST" && url.includes("/api/mode/live")) {
        posts.push(url);
        const lp = opts.livePost ?? { status: 200, body: { ok: true, new_mode: "LIVE" } };
        return Promise.resolve(
          new Response(JSON.stringify(lp.body), {
            status: lp.status,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      const body = url.includes("/api/baseline/state")
        ? { enabled: false, books: [], tick_count: 0 }
        : url.includes("/api/mode")
          ? {
              current: "PAPER",
              persisted: "PAPER",
              can_demo: true,
              can_paper: true,
              can_live: opts.canLive,
              blockers: { live: opts.blockers ?? [] },
              broker: "alpaca",
            }
          : {};
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as unknown as typeof fetch;
    return posts;
  }

  // P.96 B1 — deliberate update of the P.91 pin: the locked row used to be
  // `disabled` (a dead control the operator read as a broken app). It is now
  // CLICKABLE: still visually locked (aria-disabled + dimmed + 🔒), clicking
  // refuses with ONE toast, opens the Go LIVE panel, and never POSTs.
  it("P.96 B1 — locked LIVE row is clickable: blockers + Go LIVE hint shown, click opens the panel, no POST", async () => {
    const posts = mockModeFetch({
      canLive: false,
      blockers: ["LIVE account key saved + verified", "Live-trading quiz passed within 30 days"],
    });
    const events: string[] = [];
    const onDrawer = (e: Event) => events.push(`drawer:${(e as CustomEvent).detail}`);
    const onFocus = (e: Event) => events.push(`focus:${(e as CustomEvent).detail}`);
    window.addEventListener("tra:open-drawer", onDrawer);
    window.addEventListener("tra:settings-focus", onFocus);
    try {
      render(withProviders(<ModeSwitcher />));
      const button = await screen.findByRole("button", { name: /mode:.*paper/i });
      fireEvent.click(button);
      const live = await screen.findByTestId("mode-option-live");
      await waitFor(() => expect(live.getAttribute("aria-disabled")).toBe("true"));
      // Locked but NOT disabled — the click must route somewhere useful.
      expect(live).not.toBeDisabled();
      expect(screen.getByTestId("live-blockers").textContent).toContain(
        "LIVE account key saved + verified",
      );
      expect(screen.getByTestId("live-open-golive").textContent).toContain("Open Go LIVE");
      fireEvent.click(live);
      // No modal, no POST — instead the Go LIVE panel opens.
      expect(screen.queryByTestId("confirm-typed-input")).toBeNull();
      expect(posts).toHaveLength(0);
      expect(events).toContain("drawer:settings");
      expect(events).toContain("focus:live-readiness");
      // Exactly ONE notification for the refusal.
      const toasts = toast._peek();
      expect(toasts).toHaveLength(1);
      expect(toasts[0]?.message).toContain("LIVE is blocked");
    } finally {
      window.removeEventListener("tra:open-drawer", onDrawer);
      window.removeEventListener("tra:settings-focus", onFocus);
    }
  });

  it("P.91 — picking LIVE opens the typed-confirm modal; Enter/confirm inert until 'LIVE' is typed", async () => {
    const posts = mockModeFetch({ canLive: true });
    render(withProviders(<ModeSwitcher />));
    const button = await screen.findByRole("button", { name: /mode:.*paper/i });
    fireEvent.click(button);
    const live = await screen.findByTestId("mode-option-live");
    await waitFor(() => expect(live).not.toBeDisabled());
    fireEvent.click(live);
    const input = await screen.findByTestId("confirm-typed-input");
    const confirmBtn = screen.getByTestId("confirm-modal-confirm");
    expect(confirmBtn).toBeDisabled();
    // A stray Enter must NOT connect.
    fireEvent.keyDown(window, { key: "Enter" });
    expect(posts).toHaveLength(0);
    fireEvent.change(input, { target: { value: "live" } }); // wrong case
    expect(confirmBtn).toBeDisabled();
    fireEvent.change(input, { target: { value: "LIVE" } });
    await waitFor(() => expect(confirmBtn).not.toBeDisabled());
    fireEvent.click(confirmBtn);
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toContain("/api/mode/live");
  });

  it("P.91 — Ctrl-K event routes through the same modal", async () => {
    mockModeFetch({ canLive: true });
    render(withProviders(<ModeSwitcher />));
    await screen.findByRole("button", { name: /mode:.*paper/i });
    await act(async () => {
      window.dispatchEvent(new CustomEvent("tra:confirm-live-switch"));
    });
    expect(await screen.findByTestId("confirm-typed-input")).toBeInTheDocument();
  });

  it("P.91 review B2-09 — Ctrl-K → LIVE with can_live=false opens NO modal and POSTs nothing", async () => {
    const posts = mockModeFetch({
      canLive: false,
      blockers: ["LIVE account key saved + verified"],
    });
    render(withProviders(<ModeSwitcher />));
    await screen.findByRole("button", { name: /mode:.*paper/i });
    // wait until the mode query has resolved can_live=false
    fireEvent.click(screen.getByRole("button", { name: /mode:.*paper/i }));
    const live = await screen.findByTestId("mode-option-live");
    // P.96 B1 — locked is signalled via aria-disabled; the row stays clickable.
    await waitFor(() => expect(live.getAttribute("aria-disabled")).toBe("true"));
    await act(async () => {
      window.dispatchEvent(new CustomEvent("tra:confirm-live-switch"));
    });
    // A stray Enter after the palette event must also be inert.
    fireEvent.keyDown(window, { key: "Enter" });
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId("confirm-typed-input")).toBeNull();
    expect(posts).toHaveLength(0);
  });

  // P.96 B1 — the three states used to collapse into one silent grey row.
  it("P.96 B1 — while /api/mode is loading, the LIVE row says 'checking', not silent grey", async () => {
    const json = (body: unknown) =>
      Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    global.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/baseline/state"))
        return json({ enabled: false, books: [], tick_count: 0 });
      if (url.includes("/api/mode")) return new Promise<Response>(() => {});
      return json({});
    }) as unknown as typeof fetch;
    render(withProviders(<ModeSwitcher />));
    const button = await screen.findByRole("button", { name: /mode:/i });
    fireEvent.click(button);
    const live = await screen.findByTestId("mode-option-live");
    expect(live.getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByTestId("live-blockers").textContent).toContain(
      "checking the LIVE gates",
    );
  });

  it("P.96 B1 — when /api/mode fails, the LIVE row says the backend is unreachable", async () => {
    const json = (body: unknown, status = 200) =>
      Promise.resolve(
        new Response(JSON.stringify(body), {
          status,
          headers: { "Content-Type": "application/json" },
        }),
      );
    global.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/baseline/state"))
        return json({ enabled: false, books: [], tick_count: 0 });
      if (url.includes("/api/mode")) return json({ detail: "boom" }, 500);
      return json({});
    }) as unknown as typeof fetch;
    render(withProviders(<ModeSwitcher />));
    const button = await screen.findByRole("button", { name: /mode:/i });
    fireEvent.click(button);
    await screen.findByTestId("mode-option-live");
    // useMode retries once (~1s backoff) before settling into error state.
    await waitFor(
      () => {
        expect(screen.getByTestId("live-blockers").textContent).toContain(
          "can't reach the backend",
        );
      },
      { timeout: 5000 },
    );
    expect(screen.getByTestId("mode-option-live").getAttribute("aria-disabled")).toBe("true");
  });

  // P.96 B1 — deliberate update: the blocking window.alert is DELETED (the
  // toast + it double-notified the same 409). The single error toast must
  // carry the readable blockers with the P.96 B3 "LIVE is locked" head.
  it("P.96 — a structured 409 renders ONE readable error toast (no alert, no [object Object])", async () => {
    mockModeFetch({
      canLive: true,
      livePost: {
        status: 409,
        body: {
          detail: {
            error: "live_unlocked_failed",
            blockers: ["Live account usable (ACTIVE, not blocked)"],
          },
        },
      },
    });
    const alertSpy = vi.spyOn(window, "alert").mockImplementation(() => {});
    render(withProviders(<ModeSwitcher />));
    const button = await screen.findByRole("button", { name: /mode:.*paper/i });
    fireEvent.click(button);
    const live = await screen.findByTestId("mode-option-live");
    await waitFor(() => expect(live).not.toBeDisabled());
    fireEvent.click(live);
    const input = await screen.findByTestId("confirm-typed-input");
    fireEvent.change(input, { target: { value: "LIVE" } });
    const confirmBtn = screen.getByTestId("confirm-modal-confirm");
    await waitFor(() => expect(confirmBtn).not.toBeDisabled());
    fireEvent.click(confirmBtn);
    await waitFor(() => {
      expect(toast._peek().filter((t) => t.tone === "error")).toHaveLength(1);
    });
    const msg = toast._peek().filter((t) => t.tone === "error")[0]?.message ?? "";
    expect(msg).toContain("LIVE is locked");
    expect(msg).toContain("Live account usable");
    expect(msg).not.toContain("[object Object]");
    expect(msg).not.toContain("live_unlocked_failed");
    expect(msg).toContain("Alpaca");
    // ONE notification: the blocking alert is gone for good.
    expect(alertSpy).not.toHaveBeenCalled();
    // No crash — the mode pill is still rendered after the failure.
    expect(screen.getByRole("button", { name: /mode:.*paper/i })).toBeInTheDocument();
    alertSpy.mockRestore();
  });
});

describe("ModeSwitcher — leaving a mode with open positions (P.107)", () => {
  // The defect: every non-LIVE target went straight to doSwitch — no modal,
  // no mention of open positions. The switch tears down and rebuilds on the
  // new venue, and every exit path downstream is mode-scoped, so the rows
  // left behind stop being managed by this app at all. It must never be
  // BLOCKED (refusing the way out of LIVE is its own hazard) — only
  // informed.
  function mockLeaveFetch(open: {
    count: number;
    symbols: string[];
    virtual: boolean;
  }) {
    const posts: string[] = [];
    global.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (init?.method === "POST") posts.push(url);
      const body = url.includes("/api/baseline/state")
        ? { enabled: false }
        : url.includes("/api/mode")
          ? {
              current: "LIVE",
              persisted: "LIVE",
              can_demo: true,
              can_paper: true,
              can_live: true,
              blockers: { live: [] },
              broker: "alpaca",
              open_positions: open,
            }
          : {};
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    }) as unknown as typeof fetch;
    return posts;
  }

  it("warns and names the symbols before abandoning real positions", async () => {
    const posts = mockLeaveFetch({
      count: 2,
      symbols: ["AAPL", "MSFT"],
      virtual: false,
    });
    render(withProviders(<ModeSwitcher />));
    fireEvent.click(await screen.findByRole("button", { name: /mode:.*live/i }));
    fireEvent.click(await screen.findByTestId("mode-option-paper"));
    // Confirm first — and nothing has been POSTed yet.
    expect(await screen.findByTestId("leave-mode-symbols")).toHaveTextContent(
      "AAPL, MSFT",
    );
    expect(posts).toHaveLength(0);
  });

  it("still lets the operator leave — the exit is never blocked", async () => {
    const posts = mockLeaveFetch({ count: 1, symbols: ["AAPL"], virtual: false });
    render(withProviders(<ModeSwitcher />));
    fireEvent.click(await screen.findByRole("button", { name: /mode:.*live/i }));
    fireEvent.click(await screen.findByTestId("mode-option-paper"));
    await screen.findByTestId("leave-mode-symbols");
    fireEvent.click(screen.getByRole("button", { name: /Switch to PAPER anyway/i }));
    await waitFor(() => expect(posts.some((u) => u.includes("/api/mode/paper"))).toBe(true));
  });

  it("does not interrupt when the open rows are virtual DEMO ones", async () => {
    // DEMO positions have no broker order and no real money behind them.
    const posts = mockLeaveFetch({ count: 3, symbols: ["AAPL"], virtual: true });
    render(withProviders(<ModeSwitcher />));
    fireEvent.click(await screen.findByRole("button", { name: /mode:.*live/i }));
    fireEvent.click(await screen.findByTestId("mode-option-paper"));
    await waitFor(() => expect(posts.some((u) => u.includes("/api/mode/paper"))).toBe(true));
    expect(screen.queryByTestId("leave-mode-symbols")).toBeNull();
  });

  it("does not interrupt when nothing is open", async () => {
    const posts = mockLeaveFetch({ count: 0, symbols: [], virtual: false });
    render(withProviders(<ModeSwitcher />));
    fireEvent.click(await screen.findByRole("button", { name: /mode:.*live/i }));
    fireEvent.click(await screen.findByTestId("mode-option-demo"));
    await waitFor(() => expect(posts.some((u) => u.includes("/api/mode/demo"))).toBe(true));
    expect(screen.queryByTestId("leave-mode-symbols")).toBeNull();
  });
});
