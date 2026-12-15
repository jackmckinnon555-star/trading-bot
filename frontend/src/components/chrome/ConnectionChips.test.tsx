/**
 * ConnectionChips tests.
 *
 * P.78.A3 — the provider state reads REST /api/health (`providers` map +
 * `demo_data_provider`) via useHealth, NOT the WS store, whose HEALTH topic
 * carries no provider fields. Covers: OK/DISABLED tone split (a missing
 * optional key is neutral, not red), DOWN → err, missing data → "status
 * unavailable" (never the old hardcoded "not loaded"), and the honest
 * simulated-prices label.
 *
 * P.106 — the six always-on chips collapsed into ONE chip + a popover. The
 * tests below are the deliberate update: each opens the popover to read a
 * row, and the NEW cases pin what makes the collapse safe — the chip is the
 * WORST of its parts and NAMES the failing one, so hiding the detail can
 * never hide a problem.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, within } from "@testing-library/react";

let healthData: Record<string, unknown> | undefined;
let healthError = false;

vi.mock("../../lib/hooks/useHealth", () => ({
  useHealth: () => ({ data: healthData, isError: healthError }),
}));
// LlmCostChip's + TasksHealthPill's hooks need a QueryClientProvider — stub
// them out; neither is under test here.
vi.mock("../../lib/hooks/useAudit", () => ({
  useLlmCost: () => ({ data: undefined }),
}));
vi.mock("./TasksHealthPill", () => ({ TasksHealthPill: () => null }));
let tasksData: { status: string; tasks: unknown[] } | undefined;
vi.mock("../../lib/hooks/useLearning", () => ({
  useHealthTasks: () => ({ data: tasksData }),
}));

import { ConnectionChips } from "./ConnectionChips";

/** Open the detail popover and return it. */
function openDetail(): HTMLElement {
  fireEvent.click(screen.getByTestId("connections-chip"));
  return screen.getByTestId("connections-popover");
}

/** The status text rendered beside a row label. */
function rowValue(name: string): string {
  const pop = screen.getByTestId("connections-popover");
  const label = within(pop).getByText(name);
  const row = label.parentElement as HTMLElement;
  return (row.lastElementChild?.textContent ?? "").trim();
}

beforeEach(() => {
  healthData = undefined;
  healthError = false;
  tasksData = undefined;
});

describe("ConnectionChips", () => {
  it("reads OK as connected and DISABLED as an optional missing key, not an error", () => {
    healthData = {
      providers: {
        alpaca: "OK",
        anthropic: "DISABLED",
        finnhub: "DISABLED",
        flexis: "OK",
      },
    };
    render(<ConnectionChips />);
    openDetail();
    expect(rowValue("Alpaca")).toBe("connected");
    expect(rowValue("Flexis")).toBe("connected");
    expect(rowValue("Anthropic")).toBe("no key (optional)");
    expect(rowValue("Finnhub")).toBe("no key (optional)");
    // No demo_data_provider in the response → no price-data row.
    expect(screen.queryByText("Price data")).not.toBeInTheDocument();
  });

  it("a missing optional key never turns the header chip red", () => {
    healthData = {
      providers: { alpaca: "OK", anthropic: "DISABLED", finnhub: "DISABLED", flexis: "DISABLED" },
    };
    render(<ConnectionChips />);
    const chip = screen.getByTestId("connections-chip").querySelector(".chip");
    expect(chip).not.toHaveClass("chip--err");
    expect(chip).not.toHaveClass("chip--warn");
    expect(chip?.textContent).toBe("CONNECTIONS");
  });

  it("NAMES the failing provider on the chip itself — collapsing detail must not hide a problem", () => {
    healthData = {
      providers: {
        alpaca: "DOWN",
        anthropic: "OK",
        finnhub: "DISABLED",
        flexis: "DISABLED",
      },
    };
    render(<ConnectionChips />);
    const chip = screen.getByTestId("connections-chip").querySelector(".chip");
    expect(chip).toHaveClass("chip--err");
    expect(chip?.textContent).toBe("ALPACA DOWN");
    openDetail();
    expect(rowValue("Alpaca")).toBe("down");
    expect(rowValue("Anthropic")).toBe("connected");
  });

  it("counts the problems when more than one thing is wrong", () => {
    healthData = {
      providers: { alpaca: "DOWN", anthropic: "OK", finnhub: "DOWN", flexis: "OK" },
    };
    render(<ConnectionChips />);
    const chip = screen.getByTestId("connections-chip").querySelector(".chip");
    expect(chip?.textContent).toBe("2 CONNECTION ISSUES");
    expect(chip).toHaveClass("chip--err");
  });

  it("says 'status unavailable' when the hook has no data", () => {
    healthData = undefined;
    render(<ConnectionChips />);
    openDetail();
    for (const name of ["Alpaca", "Anthropic", "Finnhub", "Flexis"]) {
      expect(rowValue(name)).toBe("status unavailable");
    }
    // The pre-P.78.A3 hardcoded dead state must be gone.
    expect(screen.queryByText(/not loaded/)).not.toBeInTheDocument();
    // Unknown is not a failure — the chip stays calm.
    const chip = screen.getByTestId("connections-chip").querySelector(".chip");
    expect(chip).not.toHaveClass("chip--err");
  });

  it("stays neutral on a query error rather than inventing a red", () => {
    healthError = true;
    render(<ConnectionChips />);
    openDetail();
    expect(rowValue("Alpaca")).toBe("status unavailable");
    const chip = screen.getByTestId("connections-chip").querySelector(".chip");
    expect(chip).not.toHaveClass("chip--err");
  });

  it("flags simulated prices as a warning, never as live", () => {
    healthData = {
      providers: { alpaca: "OK" },
      demo_data_provider: "synthetic",
    };
    render(<ConnectionChips />);
    const chip = screen.getByTestId("connections-chip").querySelector(".chip");
    expect(chip).toHaveClass("chip--warn");
    expect(chip?.textContent).toBe("PRICE DATA SIMULATED");
    openDetail();
    expect(rowValue("Price data")).toBe("simulated");
  });

  it("labels the delayed yfinance feed neutrally, not green", () => {
    healthData = {
      providers: { alpaca: "OK" },
      demo_data_provider: "yfinance",
    };
    render(<ConnectionChips />);
    openDetail();
    expect(rowValue("Price data")).toBe("delayed (yfinance)");
    const chip = screen.getByTestId("connections-chip").querySelector(".chip");
    expect(chip).not.toHaveClass("chip--err");
    expect(chip).not.toHaveClass("chip--warn");
  });

  it("closes the popover on Escape", () => {
    healthData = { providers: { alpaca: "OK" } };
    render(<ConnectionChips />);
    openDetail();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("connections-popover")).toBeNull();
  });
});

describe("ConnectionChips — provider status vocabulary", () => {
  // P.106 — collapsing the chips into one aggregate made every
  // miscategorisation loud, which is how this one surfaced: a DEMO boot
  // reports alpaca=UNKNOWN (the client's health() carried no status field)
  // and the old classifier fell through to RED. "Not reported" is not
  // "down"; "unwired" is.
  it("treats UNKNOWN as not-reported, not as a failure", () => {
    healthData = { providers: { alpaca: "UNKNOWN", anthropic: "DISABLED", finnhub: "DISABLED", flexis: "DISABLED" } };
    render(<ConnectionChips />);
    const chip = screen.getByTestId("connections-chip").querySelector(".chip");
    expect(chip).not.toHaveClass("chip--err");
    expect(chip?.textContent).toBe("CONNECTIONS");
    openDetail();
    expect(rowValue("Alpaca")).toBe("not reported");
  });

  it("treats UNWIRED as a real failure — no broker is attached", () => {
    healthData = { providers: { alpaca: "UNWIRED" } };
    render(<ConnectionChips />);
    const chip = screen.getByTestId("connections-chip").querySelector(".chip");
    expect(chip).toHaveClass("chip--err");
    expect(chip?.textContent).toBe("ALPACA NOT CONNECTED");
  });
});

describe("ConnectionChips — background tasks feed the aggregate", () => {
  // P.106 — the task-health pill moved INTO this popover. If its state did
  // not also feed the chip, collapsing it would hide a stalled loop behind
  // a green header — the exact failure the indicator exists to prevent.
  const beat = new Date().toISOString();
  const loop = (name: string, over: Record<string, unknown> = {}) => ({
    name,
    alive: true,
    spawned: true,
    in_grace: false,
    safety: false,
    last_heartbeat_ts: beat,
    expected_interval_s: 60,
    last_error: null,
    ...over,
  });

  it("stays calm when every loop is running", () => {
    healthData = { providers: { alpaca: "OK" } };
    tasksData = { status: "ok", tasks: [loop("a"), loop("b")] };
    render(<ConnectionChips />);
    const chip = screen.getByTestId("connections-chip").querySelector(".chip");
    expect(chip?.textContent).toBe("CONNECTIONS");
    openDetail();
    expect(rowValue("Background tasks")).toBe("2/2 running");
  });

  it("turns the header chip red when a safety loop is down", () => {
    healthData = { providers: { alpaca: "OK" } };
    tasksData = {
      status: "ok",
      tasks: [
        loop("ok_loop"),
        loop("breaker_loop", {
          safety: true,
          alive: false,
          last_heartbeat_ts: new Date(Date.now() - 86_400_000).toISOString(),
        }),
      ],
    };
    render(<ConnectionChips />);
    const chip = screen.getByTestId("connections-chip").querySelector(".chip");
    expect(chip).toHaveClass("chip--err");
    openDetail();
    expect(rowValue("Background tasks")).toMatch(/safety loop down: breaker_loop/);
  });
});
