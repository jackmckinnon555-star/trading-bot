/**
 * ReportsCard — P.48.
 *
 * Surfaces the auto-written report files (daily/weekly/monthly/
 * quarterly/seasonal/annual) that the unified scheduler drops into
 * the operator's Desktop folder. Shows the folder path, the latest
 * file per cadence, and an "Open folder" button.
 *
 * The operator asked for report FILES "somewhere easily accessible"
 * instead of email — this card is the in-app handle to that folder.
 */
import { useState } from "react";
import { Panel, Pill } from "../primitives";
import {
  useOpenReportsFolder,
  useReportsOutputStatus,
  useSendTestReportEmail,
} from "../../lib/hooks/useReports";
// P.96 A1 — the browse list is extracted so the header Reports drawer can
// reuse it; the card's rendering is unchanged (default = new-tab anchors).
import {
  BrowseReportsList,
  CADENCE_LABEL,
  fmtWhen,
} from "../domain/BrowseReportsList";

export function ReportsCard(): JSX.Element {
  const { data, isError } = useReportsOutputStatus();
  const openFolder = useOpenReportsFolder();
  const sendTest = useSendTestReportEmail();
  // P.88 — in-app report browser (the sidebar's Reports destination).
  const [browsing, setBrowsing] = useState(false);

  if (isError || !data) {
    return (
      <Panel title="REPORTS">
        <div style={emptyCopy}>Loading report status…</div>
      </Panel>
    );
  }

  return (
    <Panel
      title="REPORTS"
      meta={
        <Pill variant={data.total_files > 0 ? "info" : "warn"}>
          {data.total_files} file{data.total_files === 1 ? "" : "s"}
        </Pill>
      }
    >
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: 8,
          padding: "var(--sp-2) var(--sp-3)",
        }}
      >
        <div style={{ fontSize: "var(--fs-xs)", color: "var(--text-tertiary)" }}>
          Reports auto-save to:
          <br />
          <span
            title={data.folder}
            style={{
              color: "var(--text-secondary)",
              fontFamily: "var(--font-mono)",
              wordBreak: "break-all",
            }}
          >
            {data.folder}
          </span>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          {data.per_cadence.map((c) => (
            <div
              key={c.cadence}
              data-cadence={c.cadence}
              style={{
                display: "grid",
                gridTemplateColumns: "90px minmax(0, 1fr)",
                alignItems: "baseline",
                gap: "var(--sp-2)",
                fontSize: "var(--fs-xs)",
              }}
            >
              <span style={{ color: "var(--text-secondary)" }}>
                {CADENCE_LABEL[c.cadence] ?? c.cadence}
              </span>
              <span
                title={c.last_path ?? undefined}
                style={{
                  color: c.last_label ? "var(--text-primary)" : "var(--text-tertiary)",
                  whiteSpace: "nowrap",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                }}
              >
                {c.last_label
                  ? `${c.last_label} · ${fmtWhen(c.last_written_at)}`
                  : "none yet"}
              </span>
            </div>
          ))}
        </div>

        <div style={{ display: "flex", gap: 8, marginTop: 2 }}>
          <button
            type="button"
            onClick={() => openFolder.mutate()}
            disabled={openFolder.isPending}
            aria-label="Open the reports folder in the file manager"
            style={{
              fontSize: "var(--fs-xs)",
              padding: "4px 10px",
              cursor: "pointer",
            }}
          >
            {openFolder.isPending ? "Opening…" : "📂 Open folder"}
          </button>
          {/* P.88 — browse + read every generated report in-app. */}
          <button
            type="button"
            onClick={() => setBrowsing((v) => !v)}
            aria-expanded={browsing}
            aria-label="Browse all generated reports in the app"
            style={{
              fontSize: "var(--fs-xs)",
              padding: "4px 10px",
              cursor: "pointer",
            }}
          >
            {browsing ? "Hide reports" : "📄 Browse reports"}
          </button>
        </div>

        {browsing && <BrowseReportsList enabled={browsing} />}
        {openFolder.isError && (
          <div role="alert" style={{ fontSize: "var(--fs-xs)", color: "var(--neg)" }}>
            Could not open the folder — browse to the path above.
          </div>
        )}

        {/* P.58.C — email delivery status + test. */}
        <div
          style={{
            borderTop: "1px solid var(--border-subtle)",
            paddingTop: 8,
            display: "flex",
            flexDirection: "column",
            gap: 6,
            fontSize: "var(--fs-xs)",
          }}
        >
          <div style={{ color: "var(--text-tertiary)" }}>
            Email delivery:{" "}
            {data.email?.enabled ? (
              <span style={{ color: "var(--pos)" }}>
                on → {data.email.recipients.join(", ")}
              </span>
            ) : (
              <span style={{ color: "var(--text-secondary)" }}>
                off — add a sending Gmail + App Password in Settings →
                Credentials (recipients:{" "}
                {(data.email?.recipients ?? []).join(", ") || "none set"})
              </span>
            )}
          </div>
          {/* P.90 C11 — the last FAILED report email is no longer silent. */}
          {data.email?.last_error ? (
            <div role="alert" style={{ color: "var(--warn, #f5a623)" }}>
              ⚠ Last report email failed ({data.email.last_error}) — check
              SMTP settings, then use "Send test email" to confirm the fix.
            </div>
          ) : null}
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <button
              type="button"
              onClick={() => sendTest.mutate()}
              disabled={sendTest.isPending}
              aria-label="Send a test report email"
              style={{
                fontSize: "var(--fs-xs)",
                padding: "4px 10px",
                cursor: "pointer",
              }}
            >
              {sendTest.isPending ? "Sending…" : "✉️ Send test email"}
            </button>
            {sendTest.data?.ok && (
              <span role="status" style={{ color: "var(--pos)" }}>
                Sent ✓
              </span>
            )}
            {sendTest.data && !sendTest.data.ok && (
              <span role="alert" style={{ color: "var(--neg)" }}>
                {sendTest.data.error === "email_not_configured"
                  ? "Add SMTP_USER + SMTP_PASSWORD in Settings first"
                  : `Failed: ${sendTest.data.error ?? "unknown"}`}
              </span>
            )}
          </div>
        </div>
      </div>
    </Panel>
  );
}

const emptyCopy: React.CSSProperties = {
  padding: "var(--sp-3)",
  color: "var(--text-tertiary)",
  fontSize: "var(--fs-xs)",
  lineHeight: 1.5,
};
