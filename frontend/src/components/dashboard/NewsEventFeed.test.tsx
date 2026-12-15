/**
 * NewsEventFeed tests — P.37 §B4.
 *
 * Covers:
 *   - empty (status:disabled) → renders ConnectButtons
 *   - populated (status:ok) → renders event rows
 *   - filter chip narrows visible rows
 */
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { NewsEventFeed } from "./NewsEventFeed";
import { api } from "../../lib/api";

function withClient(node: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return <QueryClientProvider client={qc}>{node}</QueryClientProvider>;
}

describe("NewsEventFeed", () => {
  beforeEach(() => {
    vi.spyOn(api, "get").mockReset();
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders single Configure button when EventRouter is disabled (P.41.G G3)", async () => {
    vi.spyOn(api, "get").mockResolvedValue({
      status: "disabled",
      items: [],
      reason: "EventRouter not wired.",
    });

    render(withClient(<NewsEventFeed />));

    // P.41.G G3 — replaced two ConnectButtons with one "Configure
    // news source →" CTA that opens Settings pre-focused on
    // finnhub_key. No more dual CTAs to choose between.
    expect(
      await screen.findByRole("button", { name: /configure news source/i }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Connect Polygon News/i }),
    ).toBeNull();
  });

  it("renders event rows when status is ok with items", async () => {
    vi.spyOn(api, "get").mockResolvedValue({
      status: "ok",
      items: [
        {
          ts: "2026-05-01T14:30:00Z",
          source: "edgar",
          kind: "8-K",
          symbol: "AAPL",
          title: "Item 4.02 non-reliance on financials",
          url: "https://www.sec.gov/foo",
        },
        {
          ts: "2026-05-01T14:25:00Z",
          source: "finnhub",
          kind: "news",
          symbol: "MSFT",
          title: "Microsoft announces new product",
          url: "https://example.com/msft",
        },
      ],
    });

    render(withClient(<NewsEventFeed />));

    expect(
      await screen.findByText(/Item 4\.02 non-reliance on financials/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Microsoft announces new product/i),
    ).toBeInTheDocument();
  });

  it("filter chip narrows visible rows", async () => {
    vi.spyOn(api, "get").mockResolvedValue({
      status: "ok",
      items: [
        {
          ts: "2026-05-01T14:30:00Z",
          source: "edgar",
          kind: "8-K",
          symbol: "AAPL",
          title: "8-K filing AAPL",
          url: "https://www.sec.gov/foo",
        },
        {
          ts: "2026-05-01T14:25:00Z",
          source: "finnhub",
          kind: "news",
          symbol: "MSFT",
          title: "MSFT news headline",
          url: "https://example.com/msft",
        },
      ],
    });

    render(withClient(<NewsEventFeed />));

    // Both render at start.
    await waitFor(() => {
      expect(screen.getByText(/8-K filing AAPL/i)).toBeInTheDocument();
      expect(screen.getByText(/MSFT news headline/i)).toBeInTheDocument();
    });

    // Click the 8-K filter chip → news row hides.
    fireEvent.click(screen.getByTestId("news-filter-8-K"));
    expect(screen.getByText(/8-K filing AAPL/i)).toBeInTheDocument();
    expect(screen.queryByText(/MSFT news headline/i)).not.toBeInTheDocument();
  });
});
