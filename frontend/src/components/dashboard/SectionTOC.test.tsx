/**
 * P.41.J — SectionTOC collapsibility tests.
 *
 * Covers:
 *   1. Renders the full TOC by default + has a hide button.
 *   2. Clicking the hide button collapses to a thin re-open tab and
 *      persists "0" to localStorage.
 *   3. Re-mounting after "0" was set renders only the re-open tab;
 *      clicking it restores the full TOC + persists "1".
 */
import { describe, expect, it, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

import { SectionTOC } from "./SectionTOC";

beforeEach(() => {
  try {
    localStorage.clear();
  } catch {
    /* ignore */
  }
});

describe("SectionTOC", () => {
  it("renders the full TOC by default", () => {
    render(<SectionTOC />);
    expect(screen.getByTestId("section-toc")).toBeInTheDocument();
    expect(screen.getByTestId("section-toc-hide")).toBeInTheDocument();
    // First section label visible
    expect(screen.getByText(/Quick Rundown/)).toBeInTheDocument();
  });

  it("clicking the hide button collapses to the re-open tab + persists", () => {
    render(<SectionTOC />);
    const hide = screen.getByTestId("section-toc-hide");
    fireEvent.click(hide);
    expect(screen.queryByTestId("section-toc")).not.toBeInTheDocument();
    expect(screen.getByTestId("section-toc-reopen")).toBeInTheDocument();
    expect(localStorage.getItem("tra:section_toc_visible")).toBe("0");
  });

  it("when localStorage flag is 0, renders only the re-open tab; clicking restores", () => {
    localStorage.setItem("tra:section_toc_visible", "0");
    render(<SectionTOC />);
    expect(screen.queryByTestId("section-toc")).not.toBeInTheDocument();
    const reopen = screen.getByTestId("section-toc-reopen");
    fireEvent.click(reopen);
    expect(screen.getByTestId("section-toc")).toBeInTheDocument();
    expect(localStorage.getItem("tra:section_toc_visible")).toBe("1");
  });
});
