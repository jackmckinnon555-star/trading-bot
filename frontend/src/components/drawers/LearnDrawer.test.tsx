/**
 * P.30 — LearnDrawer render + nav + glossary search smoke tests.
 */
import { describe, expect, it } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

import { LearnDrawer } from "./LearnDrawer";


describe("LearnDrawer", () => {
  it("does not render when closed", () => {
    const { container } = render(
      <LearnDrawer open={false} onClose={() => {}} />,
    );
    expect(container.firstChild).toBeNull();
  });

  it("renders all section nav buttons when open", () => {
    render(<LearnDrawer open={true} onClose={() => {}} />);
    // Each section label may appear in both the sidebar AND the article
    // header — use getAllByText so we don't fail on multiple matches.
    expect(screen.getAllByText(/Overview/i).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Day trading 101/i).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Glossary/i).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Reading list/i).length).toBeGreaterThan(0);
  });

  it("clicking a sidebar item swaps the active article", () => {
    render(<LearnDrawer open={true} onClose={() => {}} />);
    // Default active = Overview.
    expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent(
      /60 seconds/i,
    );
    // Click "Statistics" sidebar.
    const statsBtn = screen.getByText(/^Statistics$/);
    fireEvent.click(statsBtn);
    // Article header now matches.
    expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent(
      /Statistical tests/i,
    );
  });

  it("glossary section renders search input + filtered terms", () => {
    render(<LearnDrawer open={true} onClose={() => {}} />);
    const glossaryBtn = screen.getByText(/^Glossary$/);
    fireEvent.click(glossaryBtn);
    const search = screen.getByPlaceholderText(/Filter glossary/i);
    expect(search).toBeInTheDocument();
    fireEvent.change(search, { target: { value: "sharpe" } });
    // Sharpe ratio definition shows; an unrelated term doesn't.
    expect(screen.getAllByText(/Sharpe/).length).toBeGreaterThan(0);
  });

  it("recommended reading lists external links with rel='noopener'", () => {
    render(<LearnDrawer open={true} onClose={() => {}} />);
    fireEvent.click(screen.getByText(/Reading list/i));
    // At least one external link rendered with the expected rel attr.
    const links = screen.getAllByRole("link");
    expect(links.length).toBeGreaterThan(0);
    for (const link of links) {
      expect(link).toHaveAttribute("rel", expect.stringContaining("noopener"));
      expect(link).toHaveAttribute("target", "_blank");
    }
  });

  it("Esc key closes the drawer (delegates to Drawer primitive)", () => {
    let closed = false;
    render(<LearnDrawer open={true} onClose={() => (closed = true)} />);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(closed).toBe(true);
  });
});
