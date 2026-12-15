/**
 * P.41.A.3 — SupportDrawer tests against the rewritten session-loop UI.
 */
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { SupportDrawer } from "./SupportDrawer";
import { toast } from "../../lib/toast";


function withClient(node: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnMount: false } },
  });
  return <QueryClientProvider client={qc}>{node}</QueryClientProvider>;
}

function _mockFetch(opts: { mode?: string; available?: boolean } = {}) {
  const mode = opts.mode ?? "DEMO";
  const available = opts.available ?? true;
  return vi.fn(async (input: RequestInfo) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/api/support/health")) {
      return new Response(
        JSON.stringify({
          status: "ok",
          anthropic_available: available,
          mode,
          governor_action: "OK",
          feature_spend_usd: 1.25,
          feature_cap_usd: 30.0,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.includes("/api/support/sessions?")) {
      return new Response(
        JSON.stringify({ status: "ok", items: [] }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.includes("/api/support/inbox")) {
      return new Response(
        JSON.stringify({ status: "ok", n_items: 0, items: [] }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    return new Response("{}", {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
}


describe("SupportDrawer (P.41.A.3)", () => {
  it("does not render when closed", () => {
    const { container } = render(
      withClient(<SupportDrawer open={false} onClose={() => {}} />),
    );
    expect(container.firstChild).toBeNull();
  });

  it("renders title + textarea + Send button when open", async () => {
    vi.stubGlobal("fetch", _mockFetch({ mode: "DEMO" }));
    render(withClient(<SupportDrawer open={true} onClose={() => {}} />));
    expect(screen.getByText(/SUPPORT AGENT/)).toBeInTheDocument();
    expect(screen.getByRole("textbox")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /SEND/ }),
    ).toBeInTheDocument();
    vi.unstubAllGlobals();
  });

  it("LIVE mode shows the read-only diagnostic banner", async () => {
    vi.stubGlobal("fetch", _mockFetch({ mode: "LIVE" }));
    render(withClient(<SupportDrawer open={true} onClose={() => {}} />));
    expect(
      await screen.findByText(/LIVE mode: agent runs in read-only/),
    ).toBeInTheDocument();
    vi.unstubAllGlobals();
  });

  it("disables Send when anthropic is unavailable", async () => {
    vi.stubGlobal("fetch", _mockFetch({ available: false }));
    render(withClient(<SupportDrawer open={true} onClose={() => {}} />));
    await screen.findByText(/anthropic/i);
    const sendBtn = screen.getByRole("button", { name: /SEND/ });
    expect(sendBtn).toBeDisabled();
    vi.unstubAllGlobals();
  });

  it("renders the INBOX and RECENT SESSIONS section headers", async () => {
    vi.stubGlobal("fetch", _mockFetch({ mode: "DEMO" }));
    render(withClient(<SupportDrawer open={true} onClose={() => {}} />));
    expect(
      await screen.findByText(/INBOX \(auto-captured failures\)/),
    ).toBeInTheDocument();
    expect(screen.getByText(/RECENT SESSIONS/)).toBeInTheDocument();
    vi.unstubAllGlobals();
  });

  it("a started Fix session is not reported as failed when the inbox row can't be marked", async () => {
    toast._reset();
    const base = _mockFetch({ mode: "DEMO" });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        const json = (body: unknown, status = 200) =>
          new Response(JSON.stringify(body), {
            status,
            headers: { "Content-Type": "application/json" },
          });
        if (url.includes("/consume")) return json({ detail: "boom" }, 500);
        if (url.includes("/api/support/inbox")) {
          return json({
            status: "ok",
            n_items: 1,
            items: [
              {
                id: 7, ts: new Date().toISOString(), source: "5xx", path: "/api/x",
                status_code: 500, payload: {}, consumed_at: null,
                consumed_by_session_id: null, consumed_outcome: null,
              },
            ],
          });
        }
        if (url.endsWith("/api/support/sessions") && init?.method === "POST") {
          return json({ ok: true, session_id: 42, status: "started", mode: "DEMO" });
        }
        return base(input);
      }),
    );
    render(withClient(<SupportDrawer open={true} onClose={() => {}} />));
    fireEvent.click(await screen.findByRole("button", { name: /fix/i }));
    await waitFor(() => {
      const msgs = toast._peek().map((t) => t.message);
      expect(msgs.some((m) => m.startsWith("Session #42 started, but the inbox row could not be marked"))).toBe(true);
      expect(msgs.some((m) => m.startsWith("Failed to start fix session"))).toBe(false);
    });
    vi.unstubAllGlobals();
  });

  it("says why when a Fix session on a captured failure is refused", async () => {
    toast._reset();
    const base = _mockFetch({ mode: "DEMO" });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        const json = (body: unknown) =>
          new Response(JSON.stringify(body), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        if (url.includes("/api/support/inbox")) {
          return json({
            status: "ok",
            n_items: 1,
            items: [
              {
                id: 7, ts: new Date().toISOString(), source: "5xx", path: "/api/x",
                status_code: 500, payload: {}, consumed_at: null,
                consumed_by_session_id: null, consumed_outcome: null,
              },
            ],
          });
        }
        if (url.endsWith("/api/support/sessions") && init?.method === "POST") {
          return json({
            ok: false,
            reason: "llm_budget_unavailable",
            detail: "spend record unreadable (RuntimeError)",
          });
        }
        return base(input);
      }),
    );
    render(withClient(<SupportDrawer open={true} onClose={() => {}} />));
    const fix = await screen.findByRole("button", { name: /fix/i });
    fireEvent.click(fix);
    await waitFor(() =>
      expect(toast._peek().map((t) => t.message)).toContain(
        "Fix session refused: spend record unreadable (RuntimeError)",
      ),
    );
    vi.unstubAllGlobals();
  });
});
