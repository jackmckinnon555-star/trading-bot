/**
 * EmailRecipientsPanel (P.91 Batch 5) — who the report emails go to.
 *
 * The honesty case matters most here: recipients alone send nothing. Until
 * SMTP_USER + SMTP_PASSWORD are stored, `email_enabled` is false and the
 * panel must say so rather than implying delivery is configured.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import type { EmailRecipientsOut } from "../../types/settings";

let data: EmailRecipientsOut | undefined;
const saveMock = vi.fn();

vi.mock("../../lib/hooks/useSettings", () => ({
  useEmailRecipients: () => ({ data }),
  useSaveEmailRecipients: () => ({
    mutateAsync: saveMock,
    isPending: false,
  }),
}));

import { EmailRecipientsPanel } from "./EmailRecipientsPanel";

function input() {
  return screen.getByLabelText(/report email recipients/i) as HTMLInputElement;
}

beforeEach(() => {
  data = undefined;
  saveMock.mockReset();
});

describe("EmailRecipientsPanel", () => {
  it("hydrates the field from the server list", () => {
    data = {
      recipients: ["contact3@example.com", "contact10@example.com"],
      source: "persisted",
      email_enabled: true,
    };
    render(<EmailRecipientsPanel />);
    expect(input().value).toBe("contact3@example.com, contact10@example.com");
    expect(screen.getByText("EMAIL ON")).toBeTruthy();
  });

  it("says EMAIL OFF and warns when SMTP creds are missing", () => {
    data = {
      recipients: ["contact3@example.com"],
      source: "persisted",
      email_enabled: false,
    };
    render(<EmailRecipientsPanel />);
    expect(screen.getByText("EMAIL OFF")).toBeTruthy();
    expect(
      screen.getByText(/no email will send until you store SMTP_USER/i),
    ).toBeTruthy();
  });

  it("marks the shipped list as a DEFAULT until the operator saves", () => {
    data = {
      recipients: ["shipped@example.com"],
      source: "config_default",
      email_enabled: false,
    };
    render(<EmailRecipientsPanel />);
    expect(screen.getByText("DEFAULT")).toBeTruthy();
  });

  it("keeps Save disabled until the field actually changes", () => {
    data = {
      recipients: ["contact3@example.com"],
      source: "persisted",
      email_enabled: true,
    };
    render(<EmailRecipientsPanel />);
    const btn = screen.getByRole("button", { name: /save recipients/i });
    expect((btn as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(input(), { target: { value: "contact25@example.com" } });
    expect((btn as HTMLButtonElement).disabled).toBe(false);
  });

  it("saves and reports an empty list as email OFF, not as an error", async () => {
    data = {
      recipients: ["contact3@example.com"],
      source: "persisted",
      email_enabled: true,
    };
    saveMock.mockResolvedValue({
      recipients: [],
      source: "persisted",
      email_enabled: false,
    });
    render(<EmailRecipientsPanel />);
    fireEvent.change(input(), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: /save recipients/i }));
    await waitFor(() =>
      expect(screen.getByText(/report email is now OFF/i)).toBeTruthy(),
    );
    expect(saveMock).toHaveBeenCalledWith("");
  });

  it("surfaces a save failure instead of silently doing nothing", async () => {
    data = {
      recipients: ["contact3@example.com"],
      source: "persisted",
      email_enabled: true,
    };
    saveMock.mockRejectedValue(new Error("not an email address: 'nope'"));
    render(<EmailRecipientsPanel />);
    fireEvent.change(input(), { target: { value: "nope" } });
    fireEvent.click(screen.getByRole("button", { name: /save recipients/i }));
    await waitFor(() =>
      expect(screen.getByRole("alert").textContent).toMatch(/not an email/i),
    );
  });
});
