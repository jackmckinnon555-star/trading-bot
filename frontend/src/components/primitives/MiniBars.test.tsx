/**
 * P.98 H — MiniBars: diverging bars around a zero line, a neutral tick for a
 * day with nothing to count, and a full-slot hover area with a title per day.
 */
import { describe, expect, it } from "vitest";
import { render } from "@testing-library/react";
import { MiniBars } from "./MiniBars";

function bars(container: HTMLElement) {
  return Array.from(container.querySelectorAll("rect[data-bar]"));
}

function hits(container: HTMLElement) {
  return Array.from(container.querySelectorAll("rect[data-hit]"));
}

describe("MiniBars", () => {
  it("draws one bar per item: up in green, down in red, around the zero line", () => {
    const { container } = render(
      <MiniBars
        width={30}
        height={20}
        data={[
          { key: "a", value: 10, title: "a" },
          { key: "b", value: -5, title: "b" },
          { key: "c", value: null, title: "c" },
        ]}
      />,
    );
    const all = bars(container);
    expect(all).toHaveLength(3);
    const up = all[0]!;
    const down = all[1]!;
    const none = all[2]!;
    expect(up.getAttribute("fill")).toBe("var(--pos)");
    expect(down.getAttribute("fill")).toBe("var(--neg)");
    expect(none.getAttribute("fill")).toBe("var(--text-tertiary)");
    const mid = 10;
    // An up bar ends at the zero line; a down bar starts there.
    expect(
      Number(up.getAttribute("y")) + Number(up.getAttribute("height")),
    ).toBeCloseTo(mid, 1);
    expect(Number(down.getAttribute("y"))).toBeCloseTo(mid, 1);
    // Heights scale to the largest absolute value.
    expect(Number(up.getAttribute("height"))).toBeGreaterThan(
      Number(down.getAttribute("height")),
    );
  });

  it("gives every day a full-height hover area covering its slot, with its title", () => {
    const { container } = render(
      <MiniBars
        width={84}
        height={16}
        data={[
          { key: "a", value: 3, title: "Wed, Sep 9 · +$3.00" },
          { key: "b", value: null, title: "Thu, Sep 10 · nothing closed" },
          { key: "c", value: 0.01, title: "Fri, Sep 11 · +$0.01" },
        ]}
      />,
    );
    const areas = hits(container);
    expect(areas).toHaveLength(3);
    for (const a of areas) {
      expect(a.getAttribute("height")).toBe("16");
      expect(a.getAttribute("pointer-events")).toBe("all");
    }
    const widths = areas.map((a) => Number(a.getAttribute("width")));
    expect(widths.reduce((s, w) => s + w, 0)).toBeCloseTo(84, 1);
    const titles = areas.map((a) => a.querySelector("title")?.textContent);
    expect(titles).toEqual([
      "Wed, Sep 9 · +$3.00",
      "Thu, Sep 10 · nothing closed",
      "Fri, Sep 11 · +$0.01",
    ]);
  });

  it("draws the highlighted bar at full strength", () => {
    const { container } = render(
      <MiniBars
        data={[
          { key: "a", value: 3, title: "a" },
          { key: "b", value: 4, title: "b", highlight: true },
        ]}
      />,
    );
    const all = bars(container);
    expect(all[0]!.getAttribute("opacity")).toBe("0.8");
    expect(all[1]!.getAttribute("opacity")).toBe("1");
  });

  it("a flat series draws neutral ticks, never a direction", () => {
    const { container } = render(
      <MiniBars
        data={[
          { key: "a", value: 0, title: "a" },
          { key: "b", value: null, title: "b" },
        ]}
      />,
    );
    for (const r of bars(container)) {
      expect(r.getAttribute("fill")).toBe("var(--text-tertiary)");
      expect(r.getAttribute("height")).toBe("1");
    }
  });

  it("P.99 — draws a muted bar grey and faint, and leaves it out of the scale", () => {
    const { container } = render(
      <MiniBars
        width={30}
        height={20}
        data={[
          { key: "a", value: -900, title: "a", muted: true },
          { key: "b", value: 10, title: "b" },
          { key: "c", value: -5, title: "c" },
        ]}
      />,
    );
    const [muted, up, down] = bars(container);
    expect(muted!.getAttribute("fill")).toBe("var(--text-tertiary)");
    expect(muted!.getAttribute("opacity")).toBe("0.5");
    expect(muted!.hasAttribute("data-muted")).toBe(true);
    // The unmuted +10 sets the scale (full half-height 9.5); the muted
    // -900 is capped at full height instead of flattening the others.
    expect(Number(up!.getAttribute("height"))).toBeCloseTo(9.5, 1);
    expect(Number(down!.getAttribute("height"))).toBeCloseTo(4.75, 1);
    expect(Number(muted!.getAttribute("height"))).toBeCloseTo(9.5, 1);
    expect(up!.getAttribute("fill")).toBe("var(--pos)");
  });

  it("P.99 — when only muted bars have values, they set the scale", () => {
    const { container } = render(
      <MiniBars
        width={30}
        height={20}
        data={[
          { key: "a", value: -8, title: "a", muted: true },
          { key: "b", value: 4, title: "b", muted: true },
          { key: "c", value: null, title: "c" },
        ]}
      />,
    );
    const [a, b] = bars(container);
    expect(Number(a!.getAttribute("height"))).toBeCloseTo(9.5, 1);
    expect(Number(b!.getAttribute("height"))).toBeCloseTo(4.75, 1);
  });

  it("renders an empty chart for no data, with its label", () => {
    const { container, getByRole } = render(
      <MiniBars data={[]} ariaLabel="This system's P&L by trading day" />,
    );
    expect(bars(container)).toHaveLength(0);
    expect(
      getByRole("img", { name: "This system's P&L by trading day" }),
    ).toBeInTheDocument();
  });
});
