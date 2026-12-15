/**
 * P.40 — DiffViewer for support-agent patch proposals.
 *
 * Renders a unified diff with each line color-coded:
 *   `+` lines tinted green, `-` lines tinted red, ` ` lines neutral.
 *   `@@` headers in muted-gray. File header band lists path + line count.
 *
 * Per-hunk approve checkboxes are NOT rendered here — the operator
 * approves the whole proposal via pending_review. This component is
 * read-only display.
 */
import type { SupportHunkSpec } from "../../types/api";

interface Props {
  hunks: SupportHunkSpec[];
  newTests?: SupportHunkSpec[];
  /** Subtle title band; defaults to "DIFF". */
  title?: string;
}

export function DiffViewer({ hunks, newTests = [], title = "DIFF" }: Props) {
  const all = [
    ...hunks.map((h) => ({ ...h, _kind: "code" as const })),
    ...newTests.map((h) => ({ ...h, _kind: "tests" as const })),
  ];

  if (all.length === 0) {
    return (
      <div
        style={{
          padding: "var(--sp-3)",
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          fontStyle: "italic",
        }}
      >
        No diff hunks to display.
      </div>
    );
  }

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-2)",
      }}
    >
      <div
        style={{
          fontSize: "var(--fs-xs)",
          letterSpacing: "0.12em",
          color: "var(--text-tertiary)",
          textTransform: "uppercase",
          fontWeight: 700,
        }}
      >
        {title}
      </div>
      {all.map((h, idx) => (
        <div
          key={`${h.file_path}-${idx}`}
          style={{
            border: "1px solid var(--border-subtle)",
            borderRadius: "var(--r-sm, 4px)",
            background: "var(--bg-base)",
            overflow: "hidden",
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              padding: "6px var(--sp-2)",
              background: "var(--bg-panel-elevated, var(--bg-panel))",
              borderBottom: "1px solid var(--border-subtle)",
              fontSize: "var(--fs-xs)",
              fontFamily: "var(--font-mono)",
            }}
          >
            <span
              style={{
                color:
                  h._kind === "tests"
                    ? "var(--cyan, #4ad6ff)"
                    : "var(--text-primary)",
              }}
            >
              {h._kind === "tests" ? "TEST" : "CODE"} · {h.file_path}
            </span>
            <span style={{ color: "var(--text-tertiary)" }}>
              {h.line_count} {h.line_count === 1 ? "line" : "lines"}
            </span>
          </div>
          <pre
            style={{
              margin: 0,
              padding: "var(--sp-2)",
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
              lineHeight: 1.45,
              overflowX: "auto",
              whiteSpace: "pre",
            }}
          >
            {h.unified_diff.split("\n").map((line, i) => {
              const tag = line[0] ?? " ";
              let color = "var(--text-secondary)";
              let bg = "transparent";
              if (tag === "+") {
                color = "var(--pos, #5dd6a4)";
                bg = "rgba(93, 214, 164, 0.06)";
              } else if (tag === "-") {
                color = "var(--neg, #f86571)";
                bg = "rgba(248, 101, 113, 0.06)";
              } else if (line.startsWith("@@")) {
                color = "var(--text-tertiary)";
              } else if (line.startsWith("---") || line.startsWith("+++")) {
                color = "var(--text-tertiary)";
              }
              return (
                <span
                  key={i}
                  style={{ color, background: bg, display: "block" }}
                >
                  {line || " "}
                </span>
              );
            })}
          </pre>
          {h.rationale ? (
            <div
              style={{
                padding: "6px var(--sp-2)",
                fontSize: "var(--fs-xs)",
                color: "var(--text-tertiary)",
                borderTop: "1px solid var(--border-subtle)",
              }}
            >
              <span
                style={{
                  letterSpacing: "0.08em",
                  textTransform: "uppercase",
                  color: "var(--text-tertiary)",
                  marginRight: 6,
                }}
              >
                why
              </span>
              {h.rationale}
            </div>
          ) : null}
        </div>
      ))}
    </div>
  );
}
