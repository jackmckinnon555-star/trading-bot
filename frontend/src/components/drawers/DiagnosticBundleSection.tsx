/**
 * DiagnosticBundleSection (P.41.E E8) — one-click "Generate support
 * bundle" for the operator's bug reports.
 *
 * Sensitive credential keys are redacted server-side; bundle is safe
 * to attach to a public bug tracker.
 *
 * Backend endpoint: POST /api/admin/diagnostic-bundle
 */
import { useState } from "react";

const BUNDLE_URL = "/api/admin/diagnostic-bundle";

export function DiagnosticBundleSection() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleGenerate = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const resp = await fetch(BUNDLE_URL, {
        method: "POST",
        credentials: "same-origin",
      });
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
      }
      const blob = await resp.blob();
      // Try to read filename from Content-Disposition
      const cd = resp.headers.get("content-disposition") || "";
      const m = /filename="?([^"]+)"?/i.exec(cd);
      const filename =
        m?.[1] ?? `tra-diagnostic-${new Date().toISOString().slice(0, 19)}.zip`;
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    } catch (e) {
      setError((e as Error).message || "failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      style={{
        marginTop: "var(--sp-3)",
        padding: "var(--sp-3)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        background: "var(--bg-app)",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: "var(--sp-2)",
        }}
      >
        <span
          style={{
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.06em",
            textTransform: "uppercase",
          }}
        >
          Diagnostic bundle
        </span>
      </div>
      <p
        style={{
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          margin: "0 0 var(--sp-2) 0",
          lineHeight: 1.5,
        }}
      >
        Zip of last 24h logs, current engine state, last 50 audit rows,
        heartbeat status, dependency versions, disk usage. Credential
        keys are redacted server-side. Attach to bug reports.
      </p>
      <button
        type="button"
        onClick={handleGenerate}
        disabled={busy}
        style={{
          background: busy ? "var(--bg-panel-elevated)" : "var(--cyan)",
          color: busy ? "var(--text-tertiary)" : "var(--bg-app)",
          border: "1px solid var(--cyan)",
          padding: "6px 14px",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
          fontWeight: 700,
          letterSpacing: "0.05em",
          borderRadius: "var(--r-sm)",
          cursor: busy ? "wait" : "pointer",
        }}
      >
        {busy ? "Generating…" : "Generate diagnostic bundle"}
      </button>
      {error && (
        <div
          role="alert"
          style={{
            color: "var(--neg)",
            fontSize: "var(--fs-xs)",
            marginTop: 6,
          }}
        >
          Error: {error}
        </div>
      )}
    </div>
  );
}
