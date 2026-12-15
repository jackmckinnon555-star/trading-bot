/**
 * FederationPanel (P.43 Phase 0) — Settings-drawer subsection.
 *
 * Shows the install's federation identity: instance_id (read-only) +
 * the operator's initials (editable). Solo mode only — team sync
 * (pairing wizard, hub status) ships in a future release.
 */
import { useEffect, useState } from "react";

import { useFederationStatus, useSetUserId } from "../../lib/hooks/useFederation";

export function FederationPanel() {
  const { data, isLoading } = useFederationStatus();
  const setUserId = useSetUserId();
  const [draft, setDraft] = useState("");

  // Seed the input from the loaded status once.
  useEffect(() => {
    if (data?.user_id) setDraft(data.user_id);
  }, [data?.user_id]);

  // P.43.A — symmetric compare: normalize BOTH sides so a mixed-case
  // value from the backend can't pin the panel permanently dirty.
  const dirty =
    data != null &&
    draft.trim().toUpperCase() !== (data.user_id ?? "").toUpperCase();

  return (
    <div
      data-testid="federation-panel"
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
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          letterSpacing: "0.06em",
          textTransform: "uppercase",
          marginBottom: "var(--sp-2)",
        }}
      >
        Federation
      </div>

      {isLoading ? (
        <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
          Loading…
        </div>
      ) : (
        <>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "auto minmax(0, 1fr)",
              gap: "4px var(--sp-2)",
              fontSize: "var(--fs-xs)",
              marginBottom: "var(--sp-2)",
            }}
          >
            <span style={{ color: "var(--text-tertiary)" }}>Mode</span>
            <span style={{ color: "var(--text-primary)" }}>
              {data?.mode ?? "solo"}
            </span>
            <span style={{ color: "var(--text-tertiary)" }}>Instance ID</span>
            <span
              title={data?.instance_id}
              style={{
                color: "var(--text-primary)",
                fontFamily: "var(--font-mono)",
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
              }}
            >
              {data?.instance_id ?? "—"}
            </span>
          </div>

          <label
            style={{
              display: "flex",
              alignItems: "center",
              gap: "var(--sp-2)",
              fontSize: "var(--fs-xs)",
              color: "var(--text-tertiary)",
              marginBottom: "var(--sp-2)",
            }}
          >
            Operator initials
            <input
              aria-label="operator initials"
              value={draft}
              maxLength={8}
              onChange={(e) => setDraft(e.target.value)}
              style={{
                width: 80,
                background: "var(--bg-panel)",
                color: "var(--text-primary)",
                border: "1px solid var(--border-subtle)",
                borderRadius: "var(--r-sm)",
                padding: "2px 6px",
                fontFamily: "var(--font-mono)",
              }}
            />
            <button
              type="button"
              disabled={!dirty || setUserId.isPending}
              onClick={() => setUserId.mutate(draft)}
              style={{
                background: dirty ? "var(--cyan)" : "var(--bg-panel-elevated)",
                color: dirty ? "var(--bg-app)" : "var(--text-tertiary)",
                border: "1px solid var(--border-subtle)",
                borderRadius: "var(--r-sm)",
                padding: "2px 10px",
                fontSize: "var(--fs-xs)",
                fontWeight: 700,
                cursor: dirty ? "pointer" : "default",
              }}
            >
              Save
            </button>
          </label>

          {/* P.43.A — surface a failed save so the operator isn't
              left guessing why nothing changed. */}
          {setUserId.isError && (
            <div
              role="alert"
              style={{
                color: "var(--neg)",
                fontSize: "var(--fs-xs)",
                marginBottom: "var(--sp-2)",
              }}
            >
              Save failed — check your connection and try again.
            </div>
          )}

          <p
            style={{
              color: "var(--text-tertiary)",
              fontSize: "var(--fs-xs)",
              margin: 0,
              lineHeight: 1.5,
            }}
          >
            Solo mode — team sync (share strategy + agent state across up
            to 5 machines) ships in a future release.
          </p>
        </>
      )}
    </div>
  );
}
