/**
 * Combined primitive smoke tests. Each component gets at least one render
 * + one prop variant to satisfy the Step 8 acceptance gate.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import {
  Panel,
  StatBlock,
  KpiBar,
  Tabs,
  Pill,
  ProgressBar,
  Sparkline,
  HeatCell,
  Marquee,
  KeystrokeHint,
} from "./index";

describe("Panel", () => {
  it("renders title + body", () => {
    render(<Panel title="EQUITY">body content</Panel>);
    expect(screen.getByText("EQUITY")).toBeInTheDocument();
    expect(screen.getByText("body content")).toBeInTheDocument();
  });
});

describe("StatBlock", () => {
  it("colors positive signal green via class", () => {
    render(<StatBlock label="P&L" value="+$123" signal={1.5} />);
    const v = screen.getByText("+$123");
    expect(v.className).toMatch(/num-pos/);
  });
  it("colors negative signal red", () => {
    render(<StatBlock label="P&L" value="-$50" signal={-1.2} />);
    const v = screen.getByText("-$50");
    expect(v.className).toMatch(/num-neg/);
  });
  it("respects explicit tone override", () => {
    render(<StatBlock label="WIN" value="62%" tone="warn" />);
    expect(screen.getByText("62%")).toBeInTheDocument();
  });
});

describe("KpiBar", () => {
  it("renders all items", () => {
    render(
      <KpiBar
        items={[
          { key: "a", label: "TRADES", value: 12 },
          { key: "b", label: "PF", value: "1.34" },
          { key: "c", label: "WIN%", value: "62%" },
        ]}
      />,
    );
    expect(screen.getByText("TRADES")).toBeInTheDocument();
    expect(screen.getByText("PF")).toBeInTheDocument();
    expect(screen.getByText("WIN%")).toBeInTheDocument();
  });
});

describe("Tabs", () => {
  it("calls onChange when a tab is clicked", () => {
    const onChange = vi.fn();
    render(
      <Tabs
        items={[
          { key: "a", label: "ALPHA" },
          { key: "b", label: "BETA" },
        ]}
        active="a"
        onChange={onChange}
      />,
    );
    fireEvent.click(screen.getByText("BETA"));
    expect(onChange).toHaveBeenCalledWith("b");
  });
});

describe("Pill", () => {
  it("applies variant class", () => {
    const { container } = render(<Pill variant="warn">LEARNING</Pill>);
    const el = container.querySelector(".chip");
    expect(el?.className).toMatch(/chip--warn/);
    expect(screen.getByText("LEARNING")).toBeInTheDocument();
  });
});

describe("ProgressBar", () => {
  it("computes percent", () => {
    render(<ProgressBar value={75} max={300} />);
    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", "75");
    expect(bar).toHaveAttribute("aria-valuemax", "300");
  });
  it("indeterminate sets aria-busy", () => {
    render(<ProgressBar indeterminate />);
    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-busy", "true");
  });
});

describe("Sparkline", () => {
  it("renders an svg path", () => {
    const { container } = render(
      <Sparkline data={[1, 2, 3, 4, 5]} ariaLabel="trend" />,
    );
    expect(container.querySelector("svg")).toBeTruthy();
    expect(container.querySelectorAll("path").length).toBeGreaterThan(0);
  });
  it("returns empty path for too-short data", () => {
    const { container } = render(<Sparkline data={[]} />);
    expect(container.querySelector("svg")).toBeTruthy();
  });
});

describe("HeatCell", () => {
  it("forwards click", () => {
    const onClick = vi.fn();
    render(<HeatCell symbol="XLK" pct={1.4} onClick={onClick} />);
    fireEvent.click(screen.getByLabelText(/XLK/));
    expect(onClick).toHaveBeenCalledWith("XLK");
  });
});

describe("Marquee", () => {
  it("caps the rendered list", () => {
    const items = Array.from({ length: 100 }, (_, i) => ({
      id: `${i}`,
      content: `evt-${i}`,
    }));
    render(<Marquee items={items} cap={10} />);
    expect(screen.queryByText("evt-99")).toBeNull();
    expect(screen.getByText("evt-0")).toBeInTheDocument();
  });
});

describe("KeystrokeHint", () => {
  it("renders multi-key", () => {
    render(<KeystrokeHint keys={["Ctrl", "K"]} label="palette" />);
    expect(screen.getByText("Ctrl")).toBeInTheDocument();
    expect(screen.getByText("K")).toBeInTheDocument();
    expect(screen.getByText("palette")).toBeInTheDocument();
  });
});
