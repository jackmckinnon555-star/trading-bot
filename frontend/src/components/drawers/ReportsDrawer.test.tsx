/**
 * P.96 A2 — ReportsDrawer tests: the header's Reports destination lists
 * files, renders a selected report in-frame, and opens the folder.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

const openFolder = vi.fn();

let filesReturn: { data: unknown; isLoading: boolean; isError: boolean };
let statusReturn: { data: unknown; isError: boolean };

vi.mock("../../lib/hooks/useReports", () => ({
  useReportFiles: () => filesReturn,
  useReportsOutputStatus: () => statusReturn,
  useOpenReportsFolder: () => ({
    mutate: openFolder,
    isPending: false,
    isError: false,
  }),
  reportFileUrl: (cadence: string, filename: string) =>
    `/api/reports/files/${cadence}/${filename}`,
}));

import { ReportsDrawer } from "./ReportsDrawer";

beforeEach(() => {
  openFolder.mockClear();
  statusReturn = {
    isError: false,
    data: { folder: "C:\\Users\\you\\Desktop\\TRA Trading Reports" },
  };
  filesReturn = {
    isLoading: false,
    isError: false,
    data: {
      folder: "C:\\x",
      count: 1,
      files: [
        {
          cadence: "weekly",
          filename: "weekly_2026-W34.html",
          label: "2026-W34",
          written_at: "2026-08-26T14:30:32Z",
          size_bytes: 38374,
        },
      ],
    },
  };
});

describe("ReportsDrawer", () => {
  it("renders nothing when closed", () => {
    const { container } = render(
      <ReportsDrawer open={false} onClose={() => {}} />,
    );
    expect(container.textContent).toBe("");
  });

  it("lists the report files when open", () => {
    render(<ReportsDrawer open onClose={() => {}} />);
    expect(screen.getByText("REPORTS")).toBeInTheDocument();
    expect(screen.getByText("2026-W34")).toBeInTheDocument();
  });

  it("selecting a report renders it in-frame with an escape hatch", () => {
    render(<ReportsDrawer open onClose={() => {}} />);
    fireEvent.click(screen.getByText("2026-W34").closest("button")!);
    const frame = screen.getByTitle("Report");
    expect(frame).toHaveAttribute(
      "src",
      "/api/reports/files/weekly/weekly_2026-W34.html",
    );
    expect(screen.getByText(/Open in new tab/)).toHaveAttribute(
      "href",
      "/api/reports/files/weekly/weekly_2026-W34.html",
    );
    // Back to the list.
    fireEvent.click(screen.getByText(/Back to list/));
    expect(screen.queryByTitle("Report")).not.toBeInTheDocument();
  });

  it("the folder button fires the open-folder mutation", () => {
    render(<ReportsDrawer open onClose={() => {}} />);
    fireEvent.click(screen.getByText(/Open folder/));
    expect(openFolder).toHaveBeenCalledTimes(1);
  });

  it("tolerates a missing output-status payload (fetch-stubbed hosts)", () => {
    statusReturn = { isError: false, data: undefined };
    render(<ReportsDrawer open onClose={() => {}} />);
    expect(screen.getByText("REPORTS")).toBeInTheDocument();
  });
});
