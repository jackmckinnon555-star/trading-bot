/**
 * P.64.B — EmptyPlaceholder + SkeletonRows primitive render tests.
 */
import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";

import { EmptyPlaceholder } from "./EmptyPlaceholder";
import { SkeletonRows } from "./SkeletonRows";

describe("EmptyPlaceholder", () => {
  it("renders the headline + hint with a status role", () => {
    render(
      <EmptyPlaceholder icon="📈" headline="No trades yet" hint="They'll appear soon." />,
    );
    expect(screen.getByRole("status")).toBeTruthy();
    expect(screen.getByText("No trades yet")).toBeTruthy();
    expect(screen.getByText("They'll appear soon.")).toBeTruthy();
  });

  it("renders without a hint", () => {
    render(<EmptyPlaceholder headline="Empty" />);
    expect(screen.getByText("Empty")).toBeTruthy();
  });
});

describe("SkeletonRows", () => {
  it("renders the requested number of shimmer rows", () => {
    render(<SkeletonRows rows={4} />);
    expect(screen.getAllByTestId("skeleton-row")).toHaveLength(4);
  });
});
