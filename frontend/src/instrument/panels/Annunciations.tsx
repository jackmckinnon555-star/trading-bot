/**
 * Annunciations (P.94) — the caution/warning panel.
 *
 * This is the first frontend consumer of `/api/incidents` and
 * `/api/alerts`. Both have been live since P.92 and, until now, the only
 * thing that ever surfaced from either was the scalar `open_incidents`
 * count on the status badge — the ledger itself, with its recurrence
 * counts and resolution notes, was invisible in the app.
 *
 * Ordering follows the flight-deck convention: severity is the OUTER
 * sort, recency the inner one. Red is reserved for conditions that
 * require action; amber is awareness.
 *
 * Both endpoints 503 when their subsystem is not wired, which is a normal
 * state rather than an error — that renders as an honest note, not a
 * failure banner.
 *
 * P.99 INC-5 — the ledger footer opens the open incidents with a Resolve
 * action (no screen could resolve one before).
 */
import { useMemo } from "react";

import { OpenIncidentsList } from "../../components/domain/OpenIncidentsList";
import { useAlerts, useIncidents, type AlertRow, type IncidentRow } from "../../lib/hooks/useOps";
import { InstrumentCard } from "../shared";

type Level = "crit" | "warn" | "info";

interface Line {
  key: string;
  level: Level;
  ts: string | null;
  text: string;
  detail?: string;
}

function levelOf(sev: string | null | undefined): Level {
  const s = (sev ?? "").toUpperCase();
  if (s === "CRITICAL" || s === "ERROR" || s === "CRIT") return "crit";
  if (s === "WARN" || s === "WARNING") return "warn";
  return "info";
}

const RANK: Record<Level, number> = { crit: 0, warn: 1, info: 2 };

export function Annunciations() {
  const incidents = useIncidents({ status: "OPEN", limit: 40 });
  const alerts = useAlerts();

  const lines = useMemo<Line[]>(() => {
    const out: Line[] = [];

    for (const i of (incidents.data?.incidents ?? []) as IncidentRow[]) {
      out.push({
        key: `i${i.id}`,
        level: levelOf(i.severity),
        ts: i.last_seen,
        text: i.action,
        detail:
          i.count > 1
            ? `seen ${i.count}x · first ${shortStamp(i.first_seen)}`
            : undefined,
      });
    }

    for (const [n, a] of ((alerts.data ?? []) as AlertRow[]).entries()) {
      out.push({
        key: `a${n}`,
        level: levelOf(a.severity),
        ts: a.ts,
        text: a.title || a.kind,
        detail: a.body || undefined,
      });
    }

    out.sort((x, y) => {
      const r = RANK[x.level] - RANK[y.level];
      if (r !== 0) return r;
      return (y.ts ?? "").localeCompare(x.ts ?? "");
    });
    return out;
  }, [incidents.data, alerts.data]);

  const ledgerOff = incidents.isError;
  const sinkOff = alerts.isError;

  const twin = (
    <div className="ins-scroll">
      <table className="ins-tw">
        <thead>
          <tr>
            <th>WHEN</th>
            <th>LEVEL</th>
            <th>WHAT</th>
            <th className="r">SEEN</th>
          </tr>
        </thead>
        <tbody>
          {lines.length === 0 ? (
            <tr>
              <td colSpan={4} style={{ color: "var(--text-tertiary)" }}>
                Nothing outstanding.
              </td>
            </tr>
          ) : (
            lines.map((l) => (
              <tr key={l.key}>
                <td>{shortStamp(l.ts)}</td>
                <td
                  style={{
                    color:
                      l.level === "crit"
                        ? "var(--neg)"
                        : l.level === "warn"
                          ? "var(--amber)"
                          : "var(--text-secondary)",
                  }}
                >
                  {l.level.toUpperCase()}
                </td>
                <td>
                  {l.text}
                  {l.detail ? (
                    <span style={{ color: "var(--text-tertiary)" }}> · {l.detail}</span>
                  ) : null}
                </td>
                <td className="r">{l.detail?.match(/seen (\d+)x/)?.[1] ?? "1"}</td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );

  return (
    <InstrumentCard title="Annunciations" twin={twin}>
      {lines.length === 0 ? (
        <div className="ins-empty">
          {ledgerOff && sinkOff
            ? "No incident ledger or alert sink wired on this instance."
            : "No cautions outstanding."}
        </div>
      ) : (
        <ul className="ins-alerts">
          {lines.slice(0, 20).map((l) => (
            <li key={l.key} className={l.level === "info" ? undefined : l.level}>
              <span className="at">{shortStamp(l.ts)}</span>
              <span>
                {l.text}
                {l.detail ? (
                  <span
                    style={{
                      color: "var(--text-tertiary)",
                      display: "block",
                      fontSize: "var(--fs-xs)",
                    }}
                  >
                    {l.detail}
                  </span>
                ) : null}
              </span>
            </li>
          ))}
        </ul>
      )}
      {incidents.data?.open_count ? (
        <details
          style={{
            marginTop: "var(--sp-2)",
            fontSize: "var(--fs-xs)",
          }}
        >
          <summary
            style={{
              cursor: "pointer",
              fontFamily: "var(--font-mono)",
              color: "var(--text-tertiary)",
            }}
          >
            {incidents.data.open_count} open incident
            {incidents.data.open_count === 1 ? "" : "s"} in the ledger — review
            and resolve
          </summary>
          <div style={{ marginTop: "var(--sp-2)" }}>
            <OpenIncidentsList limit={40} />
          </div>
        </details>
      ) : null}
    </InstrumentCard>
  );
}

function shortStamp(iso: string | null | undefined): string {
  if (!iso) return "--:--";
  const d = new Date(/Z|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return "--:--";
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
