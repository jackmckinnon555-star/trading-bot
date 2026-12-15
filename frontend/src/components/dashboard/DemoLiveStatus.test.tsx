/**
 * P.45.G3 — DemoLiveStatus strip tests.
 *
 * Covers: renders only in DEMO; shows the data-source label + armed
 * count; surfaces an engine-stopped state; reflects a degraded feed.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";

let modeData: { current: string } | undefined;
let healthData: Record<string, unknown> | undefined;
let strategiesData: { strategies: { id: string; enabled: boolean }[] } | undefined;

vi.mock("../../lib/hooks/useMode", () => ({
  useMode: () => ({ data: modeData }),
}));
vi.mock("../../lib/hooks/useHealth", () => ({
  useHealth: () => ({ data: healthData }),
}));
vi.mock("../../lib/hooks/useStrategies", () => ({
  useStrategies: () => ({ data: strategiesData, dataUpdatedAt: 0 }),
}));

import { DemoLiveStatus } from "./DemoLiveStatus";

beforeEach(() => {
  modeData = { current: "DEMO" };
  healthData = { demo_data_source: "live", engine: { running: true } };
  strategiesData = {
    strategies: [
      { id: "MOMENTUM_V2", enabled: true },
      { id: "PAIRS_STAT_ARB", enabled: true },
      { id: "CALENDAR_SEASONALITY", enabled: false },
      { id: "HELLO_WORLD", enabled: true }, // smoke-test no-op — not armed
    ],
  };
});

describe("DemoLiveStatus", () => {
  it("renders the strip in DEMO with live data + armed count", () => {
    render(<DemoLiveStatus />);
    expect(screen.getByTestId("demo-live-status")).toBeInTheDocument();
    expect(screen.getByText(/live market data/)).toBeInTheDocument();
    // 2 enabled, non-HELLO_WORLD strategies are armed.
    expect(screen.getByTestId("demo-live-armed")).toHaveTextContent(
      "2 strategies armed",
    );
  });

  it("renders nothing outside DEMO mode", () => {
    modeData = { current: "PAPER" };
    const { container } = render(<DemoLiveStatus />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows 'engine stopped' when the engine is not running", () => {
    healthData = { demo_data_source: "live", engine: { running: false } };
    render(<DemoLiveStatus />);
    expect(screen.getByText(/engine stopped/)).toBeInTheDocument();
  });

  it("reflects a degraded data feed", () => {
    healthData = { demo_data_source: "degraded", engine: { running: true } };
    render(<DemoLiveStatus />);
    expect(screen.getByText(/data degraded/)).toBeInTheDocument();
  });

  // P.49 — distinguish the real-time Alpaca feed from delayed yfinance.
  it("labels the live Alpaca data feed", () => {
    healthData = {
      demo_data_source: "live",
      demo_data_provider: "alpaca",
      engine: { running: true },
    };
    render(<DemoLiveStatus />);
    expect(screen.getByText(/live data · Alpaca/)).toBeInTheDocument();
  });

  it("labels the delayed yfinance fallback feed", () => {
    healthData = {
      demo_data_source: "live",
      demo_data_provider: "yfinance",
      engine: { running: true },
    };
    render(<DemoLiveStatus />);
    expect(screen.getByText(/yfinance \(delayed\)/)).toBeInTheDocument();
  });
});
