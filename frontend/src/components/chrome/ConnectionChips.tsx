/**
 * ConnectionChips — the header's connection indicator.
 *
 * P.106 — this used to render SIX always-on chips (WS · ALPACA · ANTHROPIC ·
 * FINNHUB · FLEXIS · DATA) plus the LLM-spend chip and the task-health pill,
 * ~830px of uppercase mono that pushed the header onto a second row and read
 * as noise to anyone who isn't a developer. It is now ONE chip that names
 * what is wrong when something is wrong ("ALPACA DOWN", "2 CONNECTION
 * ISSUES") and simply reads CONNECTIONS when nothing is — with every
 * individual signal one click away in a popover. No signal was dropped: the
 * aggregate is the worst of its parts, so a red provider still turns the
 * header red.
 *
 * P.78.A3 — provider rows read the REST /api/health `providers` map (via
 * useHealth), NOT the WS store's HEALTH slice: the WS HEALTH topic carries no
 * provider fields and no heartbeat, so the old WS-backed chips showed "not
 * loaded" forever. The chip set matches the backend's actual provider keys —
 * alpaca / anthropic / finnhub / flexis — plus DATA for the live price-feed
 * family (`demo_data_provider`).
 */
import { useEffect, useRef, useState } from "react";

import { useStore, selectConnection } from "../../lib/store";
import { useHealth } from "../../lib/hooks/useHealth";
import { useHealthTasks } from "../../lib/hooks/useLearning";
import { summarizeTasks } from "../../lib/taskHealth";
import { Pill, type PillVariant } from "../primitives";
import { LlmCostChip } from "./LlmCostChip";
import { TasksHealthPill } from "./TasksHealthPill";

interface Row {
  name: string;
  variant: PillVariant;
  text: string;
}

const RANK: Record<string, number> = { err: 3, warn: 2, neutral: 1, ok: 0 };

export function ConnectionChips() {
  const conn = useStore(selectConnection);
  const { data: health, isError } = useHealth();
  const { data: tasks } = useHealthTasks();
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLSpanElement | null>(null);

  // Click-away + Escape close, matching the other header popovers.
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!wrapRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const wsVariant: PillVariant =
    conn === "open"
      ? "ok"
      : conn === "connecting" || conn === "reconnecting"
        ? "warn"
        : conn === "closed"
          ? "err"
          : "neutral";
  const wsText =
    conn === "open"
      ? "connected"
      : conn === "connecting"
        ? "connecting…"
        : conn === "reconnecting"
          ? "reconnecting…"
          : conn === "closed"
            ? "disconnected"
            : "idle";

  // Backend values are wider than the api.ts union ("DISABLED", "UNWIRED"
  // fallbacks) — treat them as opaque strings and classify per provider.
  const providers = health?.providers as Record<string, string> | undefined;
  // Query error or missing map → honestly "unavailable" (neutral), never a
  // hardcoded red.
  const unavailable = isError || providers === undefined;
  const dataProvider = health?.demo_data_provider;

  const rows: Row[] = [
    { name: "Live updates", variant: wsVariant, text: wsText },
    { name: "Alpaca", ...classifyProvider(providers?.alpaca, unavailable) },
    { name: "Anthropic", ...classifyProvider(providers?.anthropic, unavailable) },
    { name: "Finnhub", ...classifyProvider(providers?.finnhub, unavailable) },
    { name: "Flexis", ...classifyProvider(providers?.flexis, unavailable) },
  ];
  if (dataProvider != null) {
    const tone = DATA_TONES[dataProvider] ?? {
      variant: "neutral" as PillVariant,
      text: dataProvider,
    };
    rows.push({ name: "Price data", ...tone });
  }
  // P.106 — the task-health pill moved into this popover, so its state must
  // also feed the aggregate. Otherwise collapsing it would HIDE a stalled
  // background loop behind a green chip — the exact failure this component
  // exists to prevent.
  if (tasks && tasks.status === "ok") {
    const t = summarizeTasks(tasks.tasks);
    const nErr = t.erroring.length;
    rows.push({
      name: "Background tasks",
      variant: t.tone === "ok" ? "ok" : t.tone === "warn" ? "warn" : "err",
      text:
        t.tone === "ok"
          ? `${t.alive}/${t.total} running`
          : t.deadSafety.length
            ? `safety loop down: ${t.deadSafety.map((x) => x.name).join(", ")}`
            : nErr
              ? `${nErr} erroring`
              : `${t.alive}/${t.total} running`,
    });
  }

  // The chip is the worst of its parts, and it SAYS what that part is.
  const worst = rows.reduce<Row | null>(
    (acc, r) => ((RANK[r.variant] ?? 0) > (RANK[acc?.variant ?? "ok"] ?? 0) ? r : acc),
    null,
  );
  const bad = rows.filter((r) => r.variant === "err" || r.variant === "warn");
  const variant: PillVariant = worst?.variant ?? "ok";
  const label =
    bad.length > 1
      ? `${bad.length} CONNECTION ISSUES`
      : bad.length === 1 && bad[0]
        ? headerLabel(bad[0])
        : "CONNECTIONS";

  return (
    <span ref={wrapRef} style={{ position: "relative", display: "inline-flex" }}>
      <button
        type="button"
        data-testid="connections-chip"
        aria-expanded={open}
        aria-label={`Connections — ${bad.length === 0 ? "all OK" : bad.map((r) => `${r.name} ${r.text}`).join(", ")}. Click for detail.`}
        onClick={() => setOpen((v) => !v)}
        style={{
          background: "transparent",
          border: "none",
          padding: 0,
          cursor: "pointer",
          display: "inline-flex",
        }}
      >
        <Pill variant={variant} dot>
          {label}
        </Pill>
      </button>
      {open ? (
        <div
          data-testid="connections-popover"
          role="dialog"
          aria-label="Connection detail"
          style={{
            position: "absolute",
            top: "calc(100% + 6px)",
            left: 0,
            zIndex: 110,
            minWidth: 280,
            background: "var(--bg-panel-elevated)",
            border: "1px solid var(--border-subtle)",
            borderRadius: "var(--r-sm)",
            padding: "var(--sp-2)",
            boxShadow: "0 6px 20px rgba(0,0,0,0.45)",
            display: "flex",
            flexDirection: "column",
            gap: 4,
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
            textAlign: "left",
          }}
        >
          {rows.map((r) => (
            <div
              key={r.name}
              style={{
                display: "flex",
                justifyContent: "space-between",
                gap: "var(--sp-3)",
                alignItems: "center",
              }}
            >
              <span style={{ color: "var(--text-secondary)" }}>{r.name}</span>
              <span
                style={{
                  color:
                    r.variant === "ok"
                      ? "var(--pos)"
                      : r.variant === "err"
                        ? "var(--neg)"
                        : r.variant === "warn"
                          ? "var(--amber)"
                          : "var(--text-tertiary)",
                }}
              >
                {r.text}
              </span>
            </div>
          ))}
          <div
            style={{
              borderTop: "1px solid var(--border-subtle)",
              marginTop: 2,
              paddingTop: 6,
              display: "flex",
              flexWrap: "wrap",
              gap: "var(--sp-2)",
              alignItems: "center",
            }}
          >
            <TasksHealthPill />
            <LlmCostChip />
          </div>
        </div>
      ) : null}
    </span>
  );
}

/**
 * The one-line label when exactly one thing is wrong. Long detail (a named
 * safety loop) stays in the popover; the chip says WHICH area is unhealthy.
 */
function headerLabel(r: Row): string {
  const detail = r.text.replace(/…$/, "");
  const combined = `${r.name} ${detail}`.toUpperCase();
  return combined.length <= 34 ? combined : `${r.name.toUpperCase()} UNHEALTHY`;
}

function classifyProvider(
  status: string | undefined,
  unavailable: boolean,
): { variant: PillVariant; text: string } {
  if (unavailable || status === undefined) {
    return { variant: "neutral", text: "status unavailable" };
  }
  if (status === "OK") return { variant: "ok", text: "connected" };
  // P.78.A3 — DISABLED means "no API key configured" for an OPTIONAL
  // provider (anthropic/finnhub/flexis degrade gracefully without keys).
  // That is a configuration fact, not an error — render it gray, not red.
  if (status === "DISABLED") {
    return { variant: "neutral", text: "no key (optional)" };
  }
  if (status === "RECONNECTING") {
    return { variant: "warn", text: "reconnecting…" };
  }
  // P.106 — UNKNOWN means the client's own health() reported no status
  // (`providers["alpaca"] = _alp_health.get("status", "UNKNOWN")`), which is
  // the normal DEMO shape. It was being rendered RED, and collapsing the
  // chips made that shout "ALPACA UNKNOWN" across the header — the collapse
  // exposed a miscategorisation that a small silent chip had hidden.
  if (status === "UNKNOWN") {
    return { variant: "neutral", text: "not reported" };
  }
  // UNWIRED is a real failure: no market-data client is attached at all.
  if (status === "UNWIRED") {
    return { variant: "err", text: "not connected" };
  }
  // DOWN / any other error string → red, verbatim.
  return { variant: "err", text: status.toLowerCase() };
}

// P.78.A3 — which real-bar family is feeding prices. Honest labels:
// yfinance works but is ~15min delayed (neutral, not green); synthetic
// prices are simulated (amber warning, never "live").
const DATA_TONES: Record<string, { variant: PillVariant; text: string }> = {
  alpaca: { variant: "ok", text: "live (Alpaca)" },
  yfinance: { variant: "neutral", text: "delayed (yfinance)" },
  synthetic: { variant: "warn", text: "simulated" },
};
