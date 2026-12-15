/**
 * P.101 review 20 — the badge popover's "Data feed" row.
 *
 * The broker's data source reads "live" whenever any REST fetch refreshed
 * its stamp — including the small-cap poll and the REST rescue of the core
 * symbols — so a stopped websocket stream showed "Data feed: live ✓" under
 * an amber badge. The row now says the stream stopped (and how many core
 * symbols the REST rescue is refilling), and is never marked OK while the
 * summary reads the feed degraded.
 */
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { SystemStatusBadge, dataFeedLabel } from "./SystemStatusBadge";

const summary: Record<string, unknown> = {
  status: "ok",
  ts: "2026-09-15T15:00:40Z",
  overall: "amber",
  reasons: ["feed_degraded", "websocket_bars_stopped", "rest_rescue_core_symbols_18"],
  engine_running: true,
  paused: false,
  kill_switch_engaged: false,
  breaker_tier: "OK",
  breaker_loss_pct: null,
  strategies_armed: 8,
  errors_1h: 0,
  warnings_1h: 0,
  last_trade_ago_s: 60,
  data_source: "live",
  most_recent_bar_age_s: 10,
  feed_degraded: true,
  core_bar_age_s: 640,
  core_symbols_stale: 18,
  core_symbols: 18,
  core_stream_stopped: true,
  core_symbols_rest_rescued: 18,
  core_rest_rescue_failing: false,
  clock_skew_s: 0,
  internet_ok: true,
  internet_last_check: null,
  db_size_mb: 12,
  wiring: { status: "ok", gaps: 0, acknowledged: 0 },
  open_incidents: 0,
};

vi.mock("../../lib/api", () => ({
  api: { get: vi.fn(async () => summary) },
}));

async function dataFeedRow(): Promise<string> {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <SystemStatusBadge />
    </QueryClientProvider>,
  );
  fireEvent.click(await screen.findByLabelText("Open system status details"));
  const label = await screen.findByText("Data feed");
  return label.parentElement?.textContent ?? "";
}

describe("dataFeedLabel", () => {
  it("names a stopped websocket stream and the REST rescue", () => {
    expect(
      dataFeedLabel({ data_source: "live", core_stream_stopped: true, core_symbols_rest_rescued: 18 }),
    ).toBe("websocket stopped · REST rescue on 18 symbols");
    expect(
      dataFeedLabel({ data_source: "live", core_stream_stopped: true, core_symbols_rest_rescued: 1 }),
    ).toBe("websocket stopped · REST rescue on 1 symbol");
    expect(
      dataFeedLabel({ data_source: "live", core_stream_stopped: true, core_symbols_rest_rescued: 0 }),
    ).toBe("websocket stopped");
    // a lapsed rescue (the poll failing) is never counted as refilling
    expect(
      dataFeedLabel({
        data_source: "live",
        core_stream_stopped: true,
        core_symbols_rest_rescued: 0,
        core_rest_rescue_failing: true,
      }),
    ).toBe("websocket stopped · REST rescue failing");
  });

  it("control — otherwise the broker's source, an em-dash when unknown", () => {
    expect(dataFeedLabel({ data_source: "live", core_stream_stopped: false })).toBe("live");
    // An older backend sends neither new field.
    expect(dataFeedLabel({ data_source: "live" })).toBe("live");
    expect(dataFeedLabel({ data_source: "degraded", core_stream_stopped: null })).toBe("degraded");
    expect(dataFeedLabel({ data_source: null })).toBe("—");
  });
});

describe("SystemStatusBadge · data feed row (review 20)", () => {
  it("a stopped stream under the REST rescue reads as such, marked ✗ (was 'live ✓')", async () => {
    const row = await dataFeedRow();
    expect(row).toContain("websocket stopped · REST rescue on 18 symbols");
    expect(row).toContain("✗");
    expect(row).not.toContain("✓");
  });

  it("a degraded feed whose source still says live is not marked ✓", async () => {
    summary.core_stream_stopped = false;
    summary.core_symbols_rest_rescued = 0;
    summary.feed_degraded = true;
    const row = await dataFeedRow();
    expect(row).toContain("live");
    expect(row).toContain("✗");
  });

  it("control — a healthy live feed stays 'live ✓'", async () => {
    summary.overall = "green";
    summary.reasons = [];
    summary.core_stream_stopped = false;
    summary.core_symbols_rest_rescued = 0;
    summary.feed_degraded = false;
    const row = await dataFeedRow();
    expect(row).toContain("live");
    expect(row).toContain("✓");
  });
});
