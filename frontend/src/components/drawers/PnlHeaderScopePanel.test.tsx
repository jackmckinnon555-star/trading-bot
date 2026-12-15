/**
 * P.98 H — the Settings switch for what the header P&L shows.
 */
import { afterEach, describe, expect, it } from "vitest";
import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { PNL_SCOPE_KEY, usePnlScope } from "../../lib/hooks/usePnlScope";
import { PnlHeaderScopePanel } from "./PnlHeaderScopePanel";

afterEach(() => {
  localStorage.removeItem(PNL_SCOPE_KEY);
});

describe("PnlHeaderScopePanel", () => {
  it("defaults to this system", () => {
    render(<PnlHeaderScopePanel />);
    expect(screen.getByRole("radio", { name: /This system \(default\)/ })).toBeChecked();
    expect(
      screen.getByRole("radio", { name: /Whole account \(previous view\)/ }),
    ).not.toBeChecked();
  });

  it("choosing the whole account persists it and tells the header", () => {
    const header = renderHook(() => usePnlScope());
    render(<PnlHeaderScopePanel />);
    act(() => {
      fireEvent.click(
        screen.getByRole("radio", { name: /Whole account \(previous view\)/ }),
      );
    });
    expect(localStorage.getItem(PNL_SCOPE_KEY)).toBe("account");
    expect(header.result.current[0]).toBe("account");
    act(() => {
      fireEvent.click(screen.getByRole("radio", { name: /This system/ }));
    });
    expect(localStorage.getItem(PNL_SCOPE_KEY)).toBe("system");
  });

  it("P.99 — says the switch drives every P/L headline and what the baseline is", () => {
    render(<PnlHeaderScopePanel />);
    expect(screen.getByText(/Choose what every P\/L headline describes/)).toBeInTheDocument();
    expect(
      screen.getByText(/your last reset, or when this app first recorded it/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/keep showing the whole account/)).not.toBeInTheDocument();
  });

  it("is the settings-focus anchor for the palette entry", () => {
    const { container } = render(<PnlHeaderScopePanel />);
    expect(container.querySelector("#fld-pnl-header-scope")).not.toBeNull();
  });
});
