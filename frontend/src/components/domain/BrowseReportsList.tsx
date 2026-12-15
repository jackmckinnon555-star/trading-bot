/**
 * BrowseReportsList — P.96 A1.
 *
 * The P.88 in-app report browser, extracted from `ReportsCard` so it can
 * live in two places: the dashboard card (unchanged default behaviour —
 * each row opens the report in a new tab) and the new header Reports
 * drawer (which passes `onSelect` to render the report in-frame).
 *
 * The extraction is move-then-reuse: the markup in default mode is kept
 * byte-identical to what `ReportsCard` rendered inline, and
 * `ReportsCard.test.tsx` (which exercises Browse reports) is the
 * regression gate — it must pass unmodified.
 */
import { reportFileUrl, useReportFiles } from "../../lib/hooks/useReports";

export const CADENCE_LABEL: Record<string, string> = {
  daily: "Daily",
  weekly: "Weekly",
  monthly: "Monthly",
  quarterly: "Quarterly",
  seasonal: "Seasonal",
  annual: "Annual",
};

export function fmtWhen(iso: string | null): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

export interface BrowseReportsListProps {
  /** Gate the fetch (the drawer passes its `open`; the card passes
   *  `browsing`). Defaults to true. */
  enabled?: boolean;
  /** When provided, rows become buttons calling this instead of anchors
   *  opening a new tab (the drawer's in-frame rendering). */
  onSelect?: (cadence: string, filename: string) => void;
  /** Constrain the list height (the card's inline value by default). */
  maxHeight?: number;
}

export function BrowseReportsList({
  enabled = true,
  onSelect,
  maxHeight = 260,
}: BrowseReportsListProps): JSX.Element {
  const filesQuery = useReportFiles(enabled);

  const rowStyle: React.CSSProperties = {
    display: "block",
    fontSize: "var(--fs-xs)",
    fontFamily: "var(--font-mono)",
    color: "var(--cyan, #4ad6ff)",
    textDecoration: "none",
    padding: "1px 0",
  };

  return (
    <div
      role="list"
      aria-label="All generated reports"
      style={{
        maxHeight,
        overflowY: "auto",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        padding: "6px 8px",
        display: "flex",
        flexDirection: "column",
        gap: 2,
      }}
    >
      {filesQuery.isLoading && (
        <span style={{ fontSize: "var(--fs-xs)", color: "var(--text-tertiary)" }}>
          Loading report list…
        </span>
      )}
      {filesQuery.isError && (
        <span role="alert" style={{ fontSize: "var(--fs-xs)", color: "var(--neg)" }}>
          Could not list reports — use "Open folder" instead.
        </span>
      )}
      {filesQuery.data && filesQuery.data.files.length === 0 && (
        <span style={{ fontSize: "var(--fs-xs)", color: "var(--text-tertiary)" }}>
          No reports generated yet.
        </span>
      )}
      {(["daily", "weekly", "monthly", "quarterly", "seasonal", "annual"] as const)
        .map((cad) => {
          const rows = (filesQuery.data?.files ?? []).filter(
            (f) => f.cadence === cad,
          );
          if (rows.length === 0) return null;
          return (
            <div key={cad} style={{ marginBottom: 4 }}>
              <div
                style={{
                  fontSize: "10px",
                  letterSpacing: "0.06em",
                  textTransform: "uppercase",
                  color: "var(--text-tertiary)",
                  margin: "4px 0 2px",
                }}
              >
                {CADENCE_LABEL[cad] ?? cad}
              </div>
              {rows.map((f) =>
                onSelect ? (
                  <button
                    key={f.filename}
                    type="button"
                    role="listitem"
                    onClick={() => onSelect(f.cadence, f.filename)}
                    title={`Read the ${cad} report for ${f.label} here`}
                    style={{
                      ...rowStyle,
                      background: "transparent",
                      border: "none",
                      textAlign: "left",
                      width: "100%",
                      cursor: "pointer",
                    }}
                  >
                    {f.label}
                    <span style={{ color: "var(--text-tertiary)", marginLeft: 6 }}>
                      {fmtWhen(f.written_at)}
                    </span>
                  </button>
                ) : (
                  <a
                    key={f.filename}
                    role="listitem"
                    href={reportFileUrl(f.cadence, f.filename)}
                    target="_blank"
                    rel="noreferrer"
                    title={`Open the ${cad} report for ${f.label} in a new tab`}
                    style={rowStyle}
                  >
                    {f.label}
                    <span style={{ color: "var(--text-tertiary)", marginLeft: 6 }}>
                      {fmtWhen(f.written_at)}
                    </span>
                  </a>
                ),
              )}
            </div>
          );
        })}
    </div>
  );
}
