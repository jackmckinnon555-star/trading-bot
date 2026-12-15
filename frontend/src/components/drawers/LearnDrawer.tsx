/**
 * LearnDrawer — operator + newcomer education curriculum (P.30).
 *
 * Sidebar nav with 10 sections covering:
 *   Overview / Day trading 101 / Four-tier learning / Strategies /
 *   Risk + survival / Statistics / Compliance + tax / How to use this app /
 *   Recommended reading / Glossary.
 *
 * Distinct from HelpDrawer (5-section quick reference). LearnDrawer is
 * the long-form curriculum — the operator opens this once, before
 * deploying capital, then refers back to specific sections as needed.
 */
import { useMemo, useState } from "react";
import { Drawer } from "./Drawer";
import { Pill } from "../primitives";
import {
  GLOSSARY,
  LEARN_SECTIONS,
  type LearnBlock,
  type LearnReference,
  type GlossaryEntry,
} from "../../lib/learn_content";


// LEARN_SECTIONS is guaranteed non-empty at module load.
const FALLBACK_SECTION = LEARN_SECTIONS[0]!;


export interface LearnDrawerProps {
  open: boolean;
  onClose: () => void;
}


export function LearnDrawer({ open, onClose }: LearnDrawerProps) {
  const [activeId, setActiveId] = useState<string>(FALLBACK_SECTION.id);
  const [glossaryQuery, setGlossaryQuery] = useState("");

  const activeSection = useMemo(
    () =>
      LEARN_SECTIONS.find((s) => s.id === activeId) ?? FALLBACK_SECTION,
    [activeId],
  );

  const filteredGlossary = useMemo(() => {
    const q = glossaryQuery.trim().toLowerCase();
    if (!q) return GLOSSARY;
    return GLOSSARY.filter(
      (g) =>
        g.term.toLowerCase().includes(q) ||
        g.definition.toLowerCase().includes(q),
    );
  }, [glossaryQuery]);

  return (
    <Drawer open={open} onClose={onClose} title="Learn · App + day-trading curriculum" width={840}>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "200px minmax(0, 1fr)",
          gap: "var(--sp-3)",
          padding: "var(--sp-3)",
          fontFamily: "var(--font-mono)",
          // P.41.M (revised per operator) — drawer body is now fully
          // scrollable as ONE region rather than two-column-with-
          // internal-scroll. Operator wants long-form content (Learn
          // articles, glossary) to scroll naturally end-to-end so
          // nothing is hidden behind a 100vh clip. The Drawer.tsx
          // parent already provides `overflow: auto` on its content
          // area; we just stop overriding it here.
          // No explicit height — children stack and grow with content.
        }}
      >
        {/* ── Sidebar ── */}
        <nav
          aria-label="Learn sections"
          style={{
            display: "flex",
            flexDirection: "column",
            gap: 2,
            overflowY: "auto",
            paddingRight: 4,
            borderRight: "1px solid var(--border-subtle)",
          }}
        >
          <SidebarHeader>SECTIONS</SidebarHeader>
          {LEARN_SECTIONS.map((s, i) => (
            <SidebarItem
              key={s.id}
              active={s.id === activeId}
              onClick={() => setActiveId(s.id)}
              minutes={s.minutes}
              index={i + 1}
            >
              {s.navLabel}
            </SidebarItem>
          ))}
        </nav>

        {/* ── Article ── */}
        <article
          style={{
            overflowY: "auto",
            paddingRight: 8,
            display: "flex",
            flexDirection: "column",
            gap: "var(--sp-3)",
          }}
        >
          <header
            style={{
              display: "flex",
              flexDirection: "column",
              gap: 4,
              borderBottom: "1px solid var(--border-subtle)",
              paddingBottom: 8,
            }}
          >
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "baseline",
              }}
            >
              <h2
                style={{
                  margin: 0,
                  fontSize: "16px",
                  color: "var(--text-primary)",
                  fontFamily: "var(--font-mono)",
                  fontWeight: 700,
                  letterSpacing: "0.02em",
                }}
              >
                {activeSection.title}
              </h2>
              <Pill variant="neutral" dot>
                {activeSection.minutes} min
              </Pill>
            </div>
            <div
              style={{
                fontSize: "12px",
                color: "var(--text-tertiary)",
              }}
            >
              {activeSection.summary}
            </div>
          </header>

          {activeSection.body.map((block, i) => (
            <BlockRenderer key={i} block={block} />
          ))}

          {/* Glossary section gets a search box + filtered list. */}
          {activeSection.id === "glossary" ? (
            <GlossaryRenderer
              query={glossaryQuery}
              setQuery={setGlossaryQuery}
              entries={filteredGlossary}
              onSeeAlso={setActiveId}
            />
          ) : null}

          <footer
            style={{
              display: "flex",
              justifyContent: "space-between",
              borderTop: "1px solid var(--border-subtle)",
              paddingTop: 12,
              marginTop: 12,
              fontSize: "10px",
              color: "var(--text-tertiary)",
            }}
          >
            <span>
              Section {LEARN_SECTIONS.findIndex((s) => s.id === activeId) + 1}{" "}
              of {LEARN_SECTIONS.length}
            </span>
            <SectionNav
              activeId={activeId}
              setActiveId={setActiveId}
            />
          </footer>
        </article>
      </div>
    </Drawer>
  );
}


// ─────────────────────────── block renderers ───────────────────────────


function BlockRenderer({ block }: { block: LearnBlock }) {
  switch (block.kind) {
    case "h":
      return (
        <h3
          style={{
            margin: "8px 0 0 0",
            fontSize: "13px",
            color: "var(--text-primary)",
            fontFamily: "var(--font-mono)",
            fontWeight: 700,
            letterSpacing: "0.02em",
          }}
        >
          {block.text}
        </h3>
      );
    case "p":
      return (
        <p
          style={{
            margin: 0,
            fontSize: "12px",
            color: "var(--text-secondary)",
            lineHeight: 1.6,
          }}
        >
          {block.text}
        </p>
      );
    case "ul":
      return (
        <ul
          style={{
            margin: 0,
            paddingLeft: 18,
            fontSize: "12px",
            color: "var(--text-secondary)",
            lineHeight: 1.6,
          }}
        >
          {block.items.map((it, i) => (
            <li key={i} style={{ marginBottom: 4 }}>
              {it}
            </li>
          ))}
        </ul>
      );
    case "ol":
      return (
        <ol
          style={{
            margin: 0,
            paddingLeft: 22,
            fontSize: "12px",
            color: "var(--text-secondary)",
            lineHeight: 1.6,
          }}
        >
          {block.items.map((it, i) => (
            <li key={i} style={{ marginBottom: 4 }}>
              {it}
            </li>
          ))}
        </ol>
      );
    case "callout":
      return <Callout tone={block.tone}>{block.text}</Callout>;
    case "table":
      return <TableBlock headers={block.headers} rows={block.rows} />;
    case "refs":
      return <ReferencesBlock items={block.items} />;
  }
}


function Callout({
  tone,
  children,
}: {
  tone: "info" | "warn" | "ok" | "neg";
  children: React.ReactNode;
}) {
  const colorByTone: Record<string, string> = {
    info: "var(--cyan, #5ec8e5)",
    warn: "var(--amber, #d4a14a)",
    ok: "var(--pos, #4ec9b0)",
    neg: "var(--neg, #ff5c5c)",
  };
  return (
    <div
      role="note"
      style={{
        display: "flex",
        gap: 8,
        padding: "8px 12px",
        borderLeft: `2px solid ${colorByTone[tone]}`,
        background: "var(--bg-app)",
        borderRadius: "var(--r-sm)",
        fontSize: "12px",
        lineHeight: 1.6,
        color: "var(--text-secondary)",
      }}
    >
      <span aria-hidden style={{ color: colorByTone[tone], fontWeight: 700 }}>
        ⓘ
      </span>
      <span>{children}</span>
    </div>
  );
}


function TableBlock({
  headers,
  rows,
}: {
  headers: string[];
  rows: string[][];
}) {
  return (
    <div style={{ overflowX: "auto" }}>
      <table
        style={{
          width: "100%",
          fontSize: "11px",
          borderCollapse: "collapse",
          fontFamily: "var(--font-mono)",
        }}
      >
        <thead>
          <tr>
            {headers.map((h, i) => (
              <th
                key={i}
                style={{
                  textAlign: "left",
                  padding: "4px 6px",
                  color: "var(--text-tertiary)",
                  fontSize: "10px",
                  letterSpacing: "0.06em",
                  fontWeight: 600,
                  borderBottom: "1px solid var(--border-subtle)",
                }}
              >
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {r.map((cell, j) => (
                <td
                  key={j}
                  style={{
                    padding: "4px 6px",
                    color: "var(--text-secondary)",
                    borderBottom: "1px solid var(--border-subtle)",
                    verticalAlign: "top",
                  }}
                >
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}


function ReferencesBlock({ items }: { items: LearnReference[] }) {
  return (
    <ul
      style={{
        margin: 0,
        padding: 0,
        listStyle: "none",
        display: "flex",
        flexDirection: "column",
        gap: 8,
      }}
    >
      {items.map((ref, i) => (
        <li
          key={i}
          style={{
            border: "1px solid var(--border-subtle)",
            borderRadius: "var(--r-sm)",
            padding: 8,
            fontSize: "11px",
            lineHeight: 1.5,
          }}
        >
          <div style={{ color: "var(--text-primary)", fontWeight: 600 }}>
            {ref.title}
          </div>
          {ref.authors || ref.year || ref.journal ? (
            <div style={{ color: "var(--text-tertiary)", fontSize: "10px" }}>
              {[ref.authors, ref.year, ref.journal]
                .filter(Boolean)
                .join(" · ")}
            </div>
          ) : null}
          {ref.notes ? (
            <div
              style={{
                color: "var(--text-secondary)",
                fontSize: "11px",
                marginTop: 4,
                fontStyle: "italic",
              }}
            >
              {ref.notes}
            </div>
          ) : null}
          <div
            style={{
              display: "flex",
              gap: 8,
              marginTop: 4,
              fontSize: "10px",
            }}
          >
            {ref.doi ? (
              <RefLink
                href={`https://doi.org/${ref.doi}`}
                label={`DOI: ${ref.doi}`}
              />
            ) : null}
            {ref.ssrn ? (
              <RefLink
                href={`https://ssrn.com/abstract=${ref.ssrn}`}
                label={`SSRN: ${ref.ssrn}`}
              />
            ) : null}
            {ref.url ? <RefLink href={ref.url} label="Open" /> : null}
          </div>
        </li>
      ))}
    </ul>
  );
}


function RefLink({ href, label }: { href: string; label: string }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      style={{
        color: "var(--cyan, #5ec8e5)",
        textDecoration: "none",
        fontFamily: "var(--font-mono)",
        fontSize: "10px",
      }}
    >
      {label} ↗
    </a>
  );
}


function GlossaryRenderer({
  query,
  setQuery,
  entries,
  onSeeAlso,
}: {
  query: string;
  setQuery: (s: string) => void;
  entries: GlossaryEntry[];
  onSeeAlso: (id: string) => void;
}) {
  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 8,
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 6,
        }}
      >
        <input
          type="text"
          placeholder="Filter glossary…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          aria-label="Filter glossary"
          style={{
            flex: 1,
            background: "transparent",
            border: "1px solid var(--border-subtle)",
            color: "var(--text-primary)",
            fontFamily: "var(--font-mono)",
            fontSize: "11px",
            padding: "6px 8px",
            borderRadius: "var(--r-sm)",
          }}
        />
        <Pill variant="neutral" dot>
          {entries.length} term{entries.length === 1 ? "" : "s"}
        </Pill>
      </div>
      <ul
        style={{
          margin: 0,
          padding: 0,
          listStyle: "none",
          display: "flex",
          flexDirection: "column",
          gap: 4,
        }}
      >
        {entries.map((g) => (
          <li
            key={g.term}
            style={{
              padding: "6px 8px",
              borderBottom: "1px solid var(--border-subtle)",
              fontSize: "11px",
              lineHeight: 1.5,
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between" }}>
              <span
                style={{
                  color: "var(--text-primary)",
                  fontWeight: 700,
                  fontFamily: "var(--font-mono)",
                }}
              >
                {g.term}
              </span>
              {g.seeAlso ? (
                <button
                  type="button"
                  onClick={() => onSeeAlso(g.seeAlso!)}
                  style={{
                    background: "transparent",
                    border: "none",
                    color: "var(--cyan, #5ec8e5)",
                    fontSize: "10px",
                    cursor: "pointer",
                    fontFamily: "var(--font-mono)",
                  }}
                >
                  see {g.seeAlso} →
                </button>
              ) : null}
            </div>
            <div style={{ color: "var(--text-secondary)", marginTop: 2 }}>
              {g.definition}
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}


function SectionNav({
  activeId,
  setActiveId,
}: {
  activeId: string;
  setActiveId: (id: string) => void;
}) {
  const idx = LEARN_SECTIONS.findIndex((s) => s.id === activeId);
  const prev = idx > 0 ? LEARN_SECTIONS[idx - 1] : null;
  const next =
    idx < LEARN_SECTIONS.length - 1 ? LEARN_SECTIONS[idx + 1] : null;
  return (
    <div style={{ display: "flex", gap: 6 }}>
      {prev ? (
        <button
          type="button"
          onClick={() => setActiveId(prev.id)}
          style={navBtnStyle}
        >
          ← {prev.navLabel}
        </button>
      ) : null}
      {next ? (
        <button
          type="button"
          onClick={() => setActiveId(next.id)}
          style={navBtnStyle}
        >
          {next.navLabel} →
        </button>
      ) : null}
    </div>
  );
}


function SidebarHeader({ children }: { children: React.ReactNode }) {
  return (
    <div
      style={{
        fontSize: "10px",
        color: "var(--text-tertiary)",
        letterSpacing: "0.10em",
        fontFamily: "var(--font-mono)",
        padding: "4px 8px 8px",
        fontWeight: 700,
      }}
    >
      {children}
    </div>
  );
}


function SidebarItem({
  active,
  onClick,
  minutes,
  index,
  children,
}: {
  active: boolean;
  onClick: () => void;
  minutes: number;
  index: number;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-current={active ? "page" : undefined}
      style={{
        background: active ? "var(--bg-app)" : "transparent",
        border: "1px solid",
        borderColor: active ? "var(--text-primary)" : "var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        padding: "6px 8px",
        textAlign: "left",
        cursor: "pointer",
        fontFamily: "var(--font-mono)",
        fontSize: "11px",
        color: active ? "var(--text-primary)" : "var(--text-secondary)",
        display: "flex",
        flexDirection: "column",
        gap: 2,
      }}
    >
      <span>
        <span
          style={{
            display: "inline-block",
            width: 18,
            color: "var(--text-tertiary)",
            fontSize: "10px",
          }}
        >
          {index < 10 ? `0${index}` : `${index}`}
        </span>
        {children}
      </span>
      <span style={{ color: "var(--text-tertiary)", fontSize: "9px" }}>
        ~{minutes} min
      </span>
    </button>
  );
}


const navBtnStyle: React.CSSProperties = {
  background: "transparent",
  border: "1px solid var(--border-subtle)",
  color: "var(--text-secondary)",
  fontFamily: "var(--font-mono)",
  fontSize: "10px",
  padding: "4px 8px",
  cursor: "pointer",
  borderRadius: "var(--r-sm)",
};
