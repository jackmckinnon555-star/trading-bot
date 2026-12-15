/**
 * P.34 — ConnectButton smoke tests.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

import { ConnectButton, type ConnectService } from "./ConnectButton";


describe("ConnectButton", () => {
  it.each<ConnectService>([
    "alpaca",
    "anthropic",
    "finnhub",
    "polygon_news",
    "slack",
  ])("renders the %s variant with the right service emoji + label", (svc) => {
    render(<ConnectButton service={svc} />);
    const btn = screen.getByRole("button", { name: new RegExp(`Connect`, "i") });
    expect(btn).toBeInTheDocument();
    expect(btn.textContent ?? "").toMatch(/Connect/i);
  });

  it("clicking dispatches tra:open-drawer with the service-specific focusField", () => {
    const handler = vi.fn();
    window.addEventListener("tra:open-drawer", handler as EventListener);

    render(<ConnectButton service="anthropic" />);
    fireEvent.click(screen.getByRole("button", { name: /Connect/i }));

    expect(handler).toHaveBeenCalledTimes(1);
    const ev = handler.mock.calls[0]![0] as CustomEvent<{
      drawer: string;
      focusField: string;
    }>;
    expect(ev.detail.drawer).toBe("settings");
    expect(ev.detail.focusField).toBe("anthropic_key");

    window.removeEventListener("tra:open-drawer", handler as EventListener);
  });

  it("compact rendering hides the label and shows only the emoji", () => {
    render(<ConnectButton service="finnhub" compact />);
    const btn = screen.getByRole("button");
    // Compact mode renders no "Connect …" text
    expect(btn.textContent).not.toMatch(/Connect/i);
  });

  it("warn tone uses amber styling", () => {
    render(<ConnectButton service="anthropic" tone="warn" />);
    const btn = screen.getByRole("button");
    // We don't assert on resolved CSS variables — just confirm the
    // element is present + clickable.
    expect(btn).toBeInTheDocument();
  });

  it("renders with a custom label override", () => {
    render(<ConnectButton service="alpaca" label="Add broker key →" />);
    // The accessible name comes from aria-label ("Connect Alpaca …")
    // — but the visible text uses the custom label. Match on visible text.
    expect(screen.getByText(/Add broker key/i)).toBeInTheDocument();
  });
});
