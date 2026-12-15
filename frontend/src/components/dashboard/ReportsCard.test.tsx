/**
 * P.48 — ReportsCard tests.
 *
 * The card surfaces the auto-written report-files folder + the latest
 * file per cadence, and an "Open folder" button. Hooks are mocked so
 * the test asserts rendering + the open-folder mutation wiring without
 * a real backend.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

const mutate = vi.fn();

let statusReturn: {
  data: unknown;
  isError: boolean;
};

const sendTest = vi.fn();

let filesReturn: {
  data: unknown;
  isLoading: boolean;
  isError: boolean;
};

vi.mock("../../lib/hooks/useReports", () => ({
  useReportsOutputStatus: () => statusReturn,
  useOpenReportsFolder: () => ({ mutate, isPending: false, isError: false }),
  useSendTestReportEmail: () => ({
    mutate: sendTest,
    isPending: false,
    data: undefined,
  }),
  // P.88 — the in-app browser list.
  useReportFiles: () => filesReturn,
  reportFileUrl: (cadence: string, filename: string) =>
    `/api/reports/files/${cadence}/${filename}`,
}));

import { ReportsCard } from "./ReportsCard";

beforeEach(() => {
  mutate.mockClear();
  statusReturn = {
    isError: false,
    data: {
      folder: "C:\\Users\\you\\Desktop\\TRA Trading Reports",
      total_files: 3,
      per_cadence: [
        {
          cadence: "daily",
          count: 1,
          last_label: "2026-06-10",
          last_path: "…\\daily\\daily_2026-06-10.html",
          last_written_at: "2026-06-10T17:00:00Z",
        },
        {
          cadence: "monthly",
          count: 1,
          last_label: "2026-05",
          last_path: "…\\monthly\\monthly_2026-05.html",
          last_written_at: "2026-06-01T17:00:00Z",
        },
        {
          cadence: "annual",
          count: 0,
          last_label: null,
          last_path: null,
          last_written_at: null,
        },
      ],
      email: {
        enabled: false,
        recipients: ["operator@example.com", "ops-backup@example.com"],
        sender_set: false,
        password_set: false,
      },
    },
  };
  filesReturn = {
    isLoading: false,
    isError: false,
    data: {
      folder: "C:\\Users\\you\\Desktop\\TRA Trading Reports",
      count: 2,
      files: [
        {
          cadence: "weekly",
          filename: "weekly_2026-W32.html",
          label: "2026-W32",
          written_at: "2026-08-10T22:00:00Z",
          size_bytes: 1234,
        },
        {
          cadence: "weekly",
          filename: "weekly_2026-W31.html",
          label: "2026-W31",
          written_at: "2026-08-03T22:00:00Z",
          size_bytes: 1200,
        },
      ],
    },
  };
});

describe("ReportsCard", () => {
  it("renders the folder path + per-cadence latest files", () => {
    render(<ReportsCard />);
    expect(
      screen.getByText(/TRA Trading Reports/),
    ).toBeInTheDocument();
    expect(screen.getByText(/2026-06-10/)).toBeInTheDocument();
    expect(screen.getByText(/2026-05/)).toBeInTheDocument();
    // cadence with no file yet renders "none yet".
    expect(screen.getByText(/none yet/)).toBeInTheDocument();
  });

  it("clicking Open folder fires the mutation", () => {
    render(<ReportsCard />);
    fireEvent.click(screen.getByRole("button", { name: /open the reports folder/i }));
    expect(mutate).toHaveBeenCalledTimes(1);
  });

  it("shows a loading state when status is unavailable", () => {
    statusReturn = { isError: true, data: undefined };
    render(<ReportsCard />);
    expect(screen.getByText(/Loading report status/)).toBeInTheDocument();
  });

  it("shows the email-delivery status + send-test button", () => {
    render(<ReportsCard />);
    expect(screen.getByText(/Email delivery:/)).toBeInTheDocument();
    expect(screen.getByText(/operator@example\.com/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /send a test report email/i }));
    expect(sendTest).toHaveBeenCalledTimes(1);
  });

  // P.88 — the in-app report browser.
  it("Browse reports expands a per-cadence list of viewable files", () => {
    render(<ReportsCard />);
    // Collapsed by default — no file links yet.
    expect(screen.queryByText("2026-W32")).not.toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: /browse all generated reports/i }),
    );
    const link = screen.getByText("2026-W32").closest("a");
    expect(link).toHaveAttribute(
      "href",
      "/api/reports/files/weekly/weekly_2026-W32.html",
    );
    expect(link).toHaveAttribute("target", "_blank");
    expect(screen.getByText("2026-W31")).toBeInTheDocument();
  });

  it("Browse reports shows an honest empty state", () => {
    filesReturn = {
      isLoading: false,
      isError: false,
      data: { folder: "x", count: 0, files: [] },
    };
    render(<ReportsCard />);
    fireEvent.click(
      screen.getByRole("button", { name: /browse all generated reports/i }),
    );
    expect(screen.getByText(/No reports generated yet/)).toBeInTheDocument();
  });
});
