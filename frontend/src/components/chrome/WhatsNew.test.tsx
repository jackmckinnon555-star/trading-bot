/**
 * P.41.C N4 — WhatsNewPill / WhatsNewModal unit tests.
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { WhatsNewPill } from "./WhatsNew";
import { CURRENT_VERSION, resetReleaseSeen } from "../../lib/release_notes";

beforeEach(() => {
  resetReleaseSeen();
});

afterEach(() => {
  resetReleaseSeen();
});

describe("WhatsNewPill", () => {
  it("renders the NEW pill when no version has been seen", () => {
    render(<WhatsNewPill />);
    expect(screen.getByLabelText(/What's new in/)).toBeTruthy();
  });

  it("hides the pill once dismissed (via modal close)", () => {
    render(<WhatsNewPill />);
    const pill = screen.getByLabelText(/What's new in/);
    fireEvent.click(pill);
    // Modal should be open; close via ✕
    const closeBtn = screen.getByLabelText("Close");
    fireEvent.click(closeBtn);
    expect(localStorage.getItem("tra:last-seen-version")).toBe(CURRENT_VERSION);
    expect(screen.queryByLabelText(/What's new in/)).toBeNull();
  });

  it("does not render the pill if version already seen", () => {
    localStorage.setItem("tra:last-seen-version", CURRENT_VERSION);
    render(<WhatsNewPill />);
    expect(screen.queryByLabelText(/What's new in/)).toBeNull();
  });

  it("renders modal when forceOpen is true even if dismissed", () => {
    localStorage.setItem("tra:last-seen-version", CURRENT_VERSION);
    let consumed = false;
    render(<WhatsNewPill forceOpen onForceConsumed={() => (consumed = true)} />);
    expect(screen.getByTestId("whats-new-modal")).toBeTruthy();
    expect(consumed).toBe(true);
  });
});
