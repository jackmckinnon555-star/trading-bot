/**
 * P.48 — auto-written report-file hooks.
 *
 * The unified report scheduler writes self-contained HTML files for
 * all six cadences (daily/weekly/monthly/quarterly/seasonal/annual)
 * into the operator's Desktop folder. These hooks surface where the
 * folder is + the latest file per cadence, and let the operator open
 * the folder with one click (desktop-only convenience).
 *
 * Routes:
 *   GET  /api/reports/output-status — folder + per-cadence last file
 *   POST /api/reports/open-folder   — open the folder in the OS file mgr
 */
import { useMutation, useQuery } from "@tanstack/react-query";

import { api } from "../api";

export interface ReportCadenceStatus {
  cadence: string;
  count: number;
  last_label: string | null;
  last_path: string | null;
  last_written_at: string | null;
}

export interface ReportEmailStatus {
  enabled: boolean;
  recipients: string[];
  sender_set: boolean;
  password_set: boolean;
  // P.90 C11 — coarse category of the last FAILED report email (null when
  // the most recent send succeeded); never carries SMTP detail.
  last_error?: string | null;
  last_error_at?: string | null;
}

export interface ReportsOutputStatus {
  folder: string;
  total_files: number;
  per_cadence: ReportCadenceStatus[];
  email?: ReportEmailStatus;
}

export interface SendTestEmailResult {
  ok: boolean;
  error?: string | null;
  missing?: string[];
  recipients: string[];
}

export interface ReportFileRow {
  cadence: string;
  filename: string;
  label: string;
  written_at: string;
  size_bytes: number;
}

export interface ReportFilesResponse {
  folder: string;
  count: number;
  files: ReportFileRow[];
}

export function useReportsOutputStatus() {
  return useQuery({
    queryKey: ["reports", "output-status"] as const,
    queryFn: () =>
      api.get<ReportsOutputStatus>("/api/reports/output-status"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    retry: 1,
  });
}

/** P.88 — the full report-file listing behind the in-app browser.
 *  Fetched only while the browser section is expanded. */
export function useReportFiles(enabled: boolean) {
  return useQuery({
    queryKey: ["reports", "files"] as const,
    queryFn: () => api.get<ReportFilesResponse>("/api/reports/files"),
    enabled,
    staleTime: 30_000,
    retry: 1,
  });
}

/** The same-origin URL that serves one report file's HTML in-app. */
export function reportFileUrl(cadence: string, filename: string): string {
  return `/api/reports/files/${encodeURIComponent(cadence)}/${encodeURIComponent(filename)}`;
}

export function useOpenReportsFolder() {
  return useMutation({
    mutationFn: () =>
      api.post<{ folder: string; opened: boolean }>(
        "/api/reports/open-folder",
        undefined,
      ),
  });
}

// P.58.C — send a one-off test email to confirm SMTP creds work.
export function useSendTestReportEmail() {
  return useMutation({
    mutationFn: () =>
      api.post<SendTestEmailResult>(
        "/api/reports/send-test-email",
        undefined,
      ),
  });
}
