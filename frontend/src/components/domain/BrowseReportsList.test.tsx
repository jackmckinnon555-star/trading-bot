/**
 * P.96 A1 — BrowseReportsList tests.
 *
 * The extracted P.88 browse list must keep the card's exact default
 * behaviour (anchors opening a new tab) and additionally support the
 * drawer's `onSelect` (buttons, in-frame rendering).
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

let filesReturn: {
  data: unknown;
  isLoading: boolean;
  isError: boolean;
};

vi.mock("../../lib/hooks/useReports", () => ({
  useReportFiles: () => filesReturn,
  reportFileUrl: (cadence: string, filename: string) =>
    `/api/reports/files/${cadence}/${filename}`,
}));

import { BrowseReportsList } from "./BrowseReportsList";

const FILES = {
  folder: "C:\\x",
  count: 3,
  files: [
    {
      cadence: "daily",
      filename: "daily_2026-08-26.html",
      label: "2026-08-26",
      written_at: "2026-08-26T20:05:14Z",
      size_bytes: 8902,
    },
    {
      cadence: "weekly",
      filename: "weekly_2026-W34.html",
      label: "2026-W34",
      written_at: "2026-08-26T14:30:32Z",
      size_bytes: 38374,
    },
    {
      cadence: "monthly",
      filename: "monthly_2026-07.html",
      label: "2026-07",
      written_at: "2026-08-26T14:30:35Z",
      size_bytes: 59055,
    },
  ],
};

beforeEach(() => {
  filesReturn = { data: FILES, isLoading: false, isError: false };
});

describe("BrowseReportsList", () => {
  it("groups files under their cadence headings", () => {
    render(<BrowseReportsList />);
    expect(screen.getByText("Daily")).toBeInTheDocument();
    expect(screen.getByText("Weekly")).toBeInTheDocument();
    expect(screen.getByText("Monthly")).toBeInTheDocument();
    expect(screen.getByText("2026-W34")).toBeInTheDocument();
  });

  it("default mode renders anchors to reportFileUrl in a new tab (the card's behaviour)", () => {
    render(<BrowseReportsList />);
    const link = screen.getByText("2026-W34").closest("a");
    expect(link).not.toBeNull();
    expect(link).toHaveAttribute(
      "href",
      "/api/reports/files/weekly/weekly_2026-W34.html",
    );
    expect(link).toHaveAttribute("target", "_blank");
  });

  it("onSelect mode renders buttons and fires with (cadence, filename)", () => {
    const onSelect = vi.fn();
    render(<BrowseReportsList onSelect={onSelect} />);
    const btn = screen.getByText("2026-W34").closest("button");
    expect(btn).not.toBeNull();
    fireEvent.click(btn!);
    expect(onSelect).toHaveBeenCalledWith("weekly", "weekly_2026-W34.html");
    // No anchors in select mode.
    expect(screen.getByText("2026-08-26").closest("a")).toBeNull();
  });

  it("honest empty state when no files exist", () => {
    filesReturn = {
      data: { folder: "C:\\x", count: 0, files: [] },
      isLoading: false,
      isError: false,
    };
    render(<BrowseReportsList />);
    expect(screen.getByText(/No reports generated yet/)).toBeInTheDocument();
  });

  it("error state points at Open folder", () => {
    filesReturn = { data: undefined, isLoading: false, isError: true };
    render(<BrowseReportsList />);
    expect(screen.getByRole("alert")).toHaveTextContent(/Open folder/);
  });
});
