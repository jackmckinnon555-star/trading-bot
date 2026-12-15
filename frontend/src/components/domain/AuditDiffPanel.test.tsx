/**
 * AuditDiffPanel smoke test (P.41.F F4).
 *
 * Coverage:
 *   1. Renders nothing when ts_from or ts_to is null.
 *   2. Renders CHANGED/ADDED/REMOVED groups for a populated diff.
 *   3. Renders the same-moment hint when ts_from === ts_to (P.41.F F2).
 *   4. Renders the no-snapshot empty state when status !== "ok".
 *   5. Renders an error message on fetch failure.
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AuditDiffPanel } from "./AuditDiffPanel";

let originalFetch: typeof fetch;

function withClient(ui: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  return <QueryClientProvider client={qc}>{ui}</QueryClientProvider>;
}

function mockFetch(handler: (url: string) => unknown, status = 200) {
  global.fetch = vi.fn((input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    const body = handler(url);
    return Promise.resolve(
      new Response(JSON.stringify(body ?? {}), {
        status,
        headers: { "Content-Type": "application/json" },
      }),
    );
  }) as unknown as typeof fetch;
}

beforeEach(() => {
  originalFetch = global.fetch;
});

afterEach(() => {
  global.fetch = originalFetch;
});

describe("AuditDiffPanel", () => {
  it("renders nothing when ts_from is null", () => {
    mockFetch(() => ({ status: "ok", added: {}, removed: {}, changed: {} }));
    const { container } = render(
      withClient(
        <AuditDiffPanel
          ts_from={null}
          ts_to="2026-05-07T13:30:00Z"
          onClose={() => {}}
        />,
      ),
    );
    expect(container.firstChild).toBeNull();
  });

  it("shows same-moment hint with Cancel when ts_from === ts_to", () => {
    mockFetch(() => ({ status: "ok" }));
    const onClose = vi.fn();
    render(
      withClient(
        <AuditDiffPanel
          ts_from="2026-05-07T13:30:00Z"
          ts_to="2026-05-07T13:30:00Z"
          onClose={onClose}
        />,
      ),
    );
    expect(screen.getByText(/same moment selected/i)).toBeTruthy();
    expect(screen.getByText(/pick a different row/i)).toBeTruthy();
    fireEvent.click(screen.getByText("Cancel"));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("renders CHANGED/ADDED/REMOVED groups for a populated diff", async () => {
    mockFetch((url) => {
      if (url.includes("/api/timemachine/diff")) {
        return {
          status: "ok",
          changed: {
            "tuned_params.MOMENTUM_V2.max_spread_bps": { from: 8.0, to: 7.2 },
          },
          added: { "freeze_windows.fomc": { until: "2026-05-14" } },
          removed: { stale_key: 42 },
          audit_rows: [],
        };
      }
      return {};
    });
    render(
      withClient(
        <AuditDiffPanel
          ts_from="2026-05-07T13:30:00Z"
          ts_to="2026-05-07T14:30:00Z"
          onClose={() => {}}
        />,
      ),
    );
    await waitFor(() =>
      expect(screen.getByText(/CHANGED \(1\)/)).toBeTruthy(),
    );
    expect(screen.getByText(/ADDED \(1\)/)).toBeTruthy();
    expect(screen.getByText(/REMOVED \(1\)/)).toBeTruthy();
  });

  it("renders the no-snapshot empty state when status !== 'ok'", async () => {
    mockFetch(() => ({ status: "no_snapshot" }));
    render(
      withClient(
        <AuditDiffPanel
          ts_from="2026-05-07T13:30:00Z"
          ts_to="2026-05-07T14:30:00Z"
          onClose={() => {}}
        />,
      ),
    );
    await waitFor(() =>
      expect(
        screen.getByText(/no snapshot available between these moments/i),
      ).toBeTruthy(),
    );
  });

  it("renders an error state when the diff fetch fails", async () => {
    mockFetch(() => ({ detail: "boom" }), 500);
    render(
      withClient(
        <AuditDiffPanel
          ts_from="2026-05-07T13:30:00Z"
          ts_to="2026-05-07T14:30:00Z"
          onClose={() => {}}
        />,
      ),
    );
    await waitFor(() =>
      expect(screen.getByText(/failed to load diff/i)).toBeTruthy(),
    );
  });
});
