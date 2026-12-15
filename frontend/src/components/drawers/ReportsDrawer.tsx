/**
 * ReportsDrawer — P.96 A2.
 *
 * The header's Reports destination: browse every generated report file
 * (daily/weekly/monthly/quarterly/seasonal/annual) and READ it in-app,
 * one click from the top-right shortcut cluster. Reuses the extracted
 * `BrowseReportsList` + the P.48 hooks — no new endpoints.
 *
 * Reports are self-contained same-origin HTML by contract (the pinned
 * self-containment tests: no http://, src=, <link>), so the iframe
 * renders them offline with no CSP work.
 */
import { useState } from "react";
import { Drawer } from "./Drawer";
import { BrowseReportsList } from "../domain/BrowseReportsList";
import {
  reportFileUrl,
  useOpenReportsFolder,
  useReportsOutputStatus,
} from "../../lib/hooks/useReports";

interface Props {
  open: boolean;
  onClose: () => void;
}

export function ReportsDrawer({ open, onClose }: Props): JSX.Element | null {
  const { data: status } = useReportsOutputStatus();
  const openFolder = useOpenReportsFolder();
  const [selected, setSelected] = useState<{
    cadence: string;
    filename: string;
  } | null>(null);

  return (
    <Drawer open={open} onClose={onClose} title="REPORTS" width={640}>
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: "var(--sp-2)",
          padding: "var(--sp-2)",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            flexWrap: "wrap",
          }}
        >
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
          {selected ? (
            <>
              <button
                type="button"
                onClick={() => setSelected(null)}
                style={{
                  fontSize: "var(--fs-xs)",
                  padding: "4px 10px",
                  cursor: "pointer",
                }}
              >
                ← Back to list
              </button>
              <a
                href={reportFileUrl(selected.cadence, selected.filename)}
                target="_blank"
                rel="noreferrer"
                style={{
                  fontSize: "var(--fs-xs)",
                  color: "var(--cyan, #4ad6ff)",
                }}
              >
                Open in new tab ↗
              </a>
            </>
          ) : null}
          {status?.folder ? (
            <span
              title={status.folder}
              style={{
                fontSize: "var(--fs-xs)",
                color: "var(--text-tertiary)",
                fontFamily: "var(--font-mono)",
                whiteSpace: "nowrap",
                overflow: "hidden",
                textOverflow: "ellipsis",
                maxWidth: 260,
              }}
            >
              {status.folder}
            </span>
          ) : null}
        </div>

        {selected ? (
          <iframe
            title="Report"
            src={reportFileUrl(selected.cadence, selected.filename)}
            sandbox="allow-same-origin"
            style={{
              width: "100%",
              height: "70vh",
              border: "1px solid var(--border-subtle)",
              borderRadius: "var(--r-sm)",
              background: "#fff",
            }}
          />
        ) : (
          <BrowseReportsList
            enabled={open}
            maxHeight={520}
            onSelect={(cadence, filename) => setSelected({ cadence, filename })}
          />
        )}
      </div>
    </Drawer>
  );
}
