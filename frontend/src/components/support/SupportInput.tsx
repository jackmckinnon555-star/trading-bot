/**
 * P.40 — Operator input for the support drawer.
 *
 * Mode picker (DIAGNOSE / PATCH / FEATURE) + textarea + send button.
 * In LIVE mode the PATCH/FEATURE buttons are disabled with an
 * inline tooltip explaining why.
 */
import { useState } from "react";

import type { SupportHealthResponse } from "../../types/api";

export type SupportMode = "DIAGNOSE" | "PATCH" | "FEATURE";

interface Props {
  health: SupportHealthResponse | undefined;
  pending: boolean;
  onSubmit: (mode: SupportMode, text: string) => void;
}

const _PLACEHOLDER: Record<SupportMode, string> = {
  DIAGNOSE:
    "Ask a diagnostic question. Example: \"why is /api/learning/refine-history returning 404?\"",
  PATCH:
    "Describe one bug. Example: \"the kpis endpoint should also include total_unrealized_pnl_today\"",
  FEATURE:
    "Describe a new feature. Example: \"add a per-symbol news ticker on the dashboard\"",
};

export function SupportInput({ health, pending, onSubmit }: Props) {
  const [mode, setMode] = useState<SupportMode>("DIAGNOSE");
  const [text, setText] = useState("");

  const isLive = health?.mode === "LIVE";
  const codeModeRefused = isLive && (mode === "PATCH" || mode === "FEATURE");

  const submit = () => {
    const trimmed = text.trim();
    if (!trimmed || pending || codeModeRefused) return;
    onSubmit(mode, trimmed);
    setText("");
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-2)" }}>
      <div
        style={{
          display: "flex",
          gap: "var(--sp-1)",
        }}
      >
        {(["DIAGNOSE", "PATCH", "FEATURE"] as SupportMode[]).map((m) => {
          const disabled = isLive && m !== "DIAGNOSE";
          const active = mode === m;
          return (
            <button
              key={m}
              type="button"
              disabled={disabled || pending}
              onClick={() => setMode(m)}
              aria-pressed={active}
              title={
                disabled
                  ? "Refused in LIVE mode. Switch to DEMO/PAPER."
                  : `Switch to ${m} mode`
              }
              style={{
                padding: "4px 10px",
                fontSize: "var(--fs-xs)",
                fontWeight: 600,
                letterSpacing: "0.08em",
                background: active
                  ? "var(--cyan-dim, rgba(74, 214, 255, 0.12))"
                  : "transparent",
                border: `1px solid ${
                  active ? "var(--cyan, #4ad6ff)" : "var(--border-default)"
                }`,
                color: disabled
                  ? "var(--text-tertiary)"
                  : active
                  ? "var(--cyan, #4ad6ff)"
                  : "var(--text-secondary)",
                borderRadius: "var(--r-sm, 4px)",
                cursor: disabled ? "not-allowed" : "pointer",
                opacity: disabled ? 0.6 : 1,
              }}
            >
              {m}
            </button>
          );
        })}
      </div>

      {codeModeRefused ? (
        <div
          role="alert"
          style={{
            padding: "var(--sp-2)",
            background: "rgba(240, 176, 77, 0.08)",
            border: "1px solid var(--amber, #f0b04d)",
            color: "var(--amber, #f0b04d)",
            fontSize: "var(--fs-xs)",
            borderRadius: "var(--r-sm, 4px)",
          }}
        >
          Code modification refused in LIVE mode. Switch to DEMO/PAPER to
          use this feature.
        </div>
      ) : null}

      <textarea
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
            e.preventDefault();
            submit();
          }
        }}
        placeholder={_PLACEHOLDER[mode]}
        rows={5}
        disabled={pending || codeModeRefused}
        style={{
          width: "100%",
          padding: "var(--sp-2)",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
          background: "var(--bg-base)",
          color: "var(--text-primary)",
          border: "1px solid var(--border-default)",
          borderRadius: "var(--r-sm, 4px)",
          resize: "vertical",
        }}
      />

      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: "var(--sp-2)",
        }}
      >
        <span style={{ color: "var(--text-tertiary)", fontSize: "11px" }}>
          {text.length}/4000 · Ctrl+Enter to send
        </span>
        <button
          type="button"
          onClick={submit}
          disabled={!text.trim() || pending || codeModeRefused}
          style={{
            padding: "6px 14px",
            fontSize: "var(--fs-xs)",
            fontWeight: 700,
            letterSpacing: "0.08em",
            background: "var(--cyan, #4ad6ff)",
            color: "var(--bg-base)",
            border: "1px solid var(--cyan, #4ad6ff)",
            borderRadius: "var(--r-sm, 4px)",
            cursor:
              !text.trim() || pending || codeModeRefused
                ? "not-allowed"
                : "pointer",
            opacity: !text.trim() || pending || codeModeRefused ? 0.5 : 1,
          }}
        >
          {pending ? "ASKING…" : "SEND →"}
        </button>
      </div>
    </div>
  );
}
