/**
 * BrandMark — the P.72 TRA Trading logo mark.
 *
 * Pins: renders an accessible inline SVG, carries the three canonical mark
 * colors, and is letters-free (no <text> element — the pre-P.72 favicon had
 * a monospace "TRA" that the abstract-chart-mark redesign removed).
 */
import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { BrandMark } from "./BrandMark";

describe("BrandMark", () => {
  it("renders an accessible svg mark", () => {
    render(<BrandMark />);
    const svg = screen.getByRole("img", { name: "TRA Trading logo" });
    expect(svg.tagName.toLowerCase()).toBe("svg");
  });

  it("respects the size prop", () => {
    render(<BrandMark size={32} />);
    const svg = screen.getByRole("img", { name: "TRA Trading logo" });
    expect(svg.getAttribute("width")).toBe("32");
    expect(svg.getAttribute("height")).toBe("32");
  });

  it("carries the three canonical mark colors and no text element", () => {
    const { container } = render(<BrandMark />);
    const html = container.innerHTML;
    expect(html).toContain("#4ad6ff"); // cyan candles
    expect(html).toContain("#2ecc71"); // green breakout candle
    expect(html).toContain("#f5a623"); // amber trend line
    expect(container.querySelector("text")).toBeNull(); // letters-free
  });
});
