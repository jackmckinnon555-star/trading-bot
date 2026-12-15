/**
 * BaselineSettingsPanel — toggle + tier inputs + reset button (P.41.H.D).
 *
 * Lives inside SettingsDrawer. Reads/writes `engine_state.baseline_config`
 * through /api/settings/baseline. Reset closes + reopens books via
 * /api/baseline/reset (P.41.H Phase B).
 */
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { Pill } from "../primitives";
import {
  useBaselineSettings,
  useBaselineState,
  useResetBaseline,
  useSaveBaselineSettings,
} from "../../lib/hooks/useBaseline";

export function BaselineSettingsPanel(): JSX.Element {
  const settingsQ = useBaselineSettings();
  const stateQ = useBaselineState({ failFast: true });
  const save = useSaveBaselineSettings();
  const reset = useResetBaseline();

  const [enabled, setEnabled] = useState<boolean>(false);
  const [startingEquity, setStartingEquity] = useState<string>("");
  const [tiersText, setTiersText] = useState<string>("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Hydrate from server when available.
  useEffect(() => {
    const s = settingsQ.data;
    if (!s) return;
    setEnabled(s.enabled);
    setStartingEquity(String(s.starting_equity));
    setTiersText(s.capital_tiers.map((t) => String(t)).join(", "));
  }, [settingsQ.data]);

  const onSave = async () => {
    setErrorMsg(null);
    const eq = Number(startingEquity);
    if (!Number.isFinite(eq) || eq <= 0) {
      setErrorMsg("Starting equity must be a positive number.");
      return;
    }
    const tiers = tiersText
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
      .map((s) => Number(s));
    if (tiers.length === 0 || tiers.some((t) => !Number.isFinite(t) || t <= 0)) {
      setErrorMsg("Capital tiers must be a comma-separated list of positive numbers.");
      return;
    }
    if (tiers.length > 6) {
      setErrorMsg("Max 6 capital tiers.");
      return;
    }
    try {
      await save.mutateAsync({
        enabled,
        starting_equity: eq,
        capital_tiers: tiers,
      });
    } catch (e: any) {
      setErrorMsg(e?.message ?? "Save failed.");
    }
  };

  const onReset = async () => {
    if (!window.confirm("Close + reopen every baseline book? Current open trades become CANCELED.")) {
      return;
    }
    try {
      await reset.mutateAsync();
    } catch {
      /* mutation surfaces error via UI */
    }
  };

  const running = stateQ.data?.enabled === true;
  return (
    <section
      style={{
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-3)",
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-2)",
      }}
    >
      <header
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: "var(--sp-2)",
        }}
      >
        <h3
          style={{
            margin: 0,
            fontSize: "var(--fs-sm)",
            fontWeight: 600,
            letterSpacing: "0.08em",
            textTransform: "uppercase",
          }}
        >
          Baseline
        </h3>
        {running ? (
          <Pill variant="info">RUNNING</Pill>
        ) : (
          <Pill variant="warn">OFF</Pill>
        )}
      </header>
      <p
        style={{
          margin: 0,
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          lineHeight: 1.5,
        }}
      >
        Parallel subsystem that runs every registered strategy against a
        virtual ${startingEquity || "10000"} book and writes a weekly
        report at{" "}
        <Link to="/baseline" style={{ color: "var(--cyan)" }}>
          /baseline
        </Link>
        . Trades never touch real capital. Toggling on/off takes effect
        after the next engine restart.
      </p>

      <label style={labelRow}>
        <span style={labelText}>Enabled</span>
        <input
          aria-label="baseline-enabled"
          type="checkbox"
          checked={enabled}
          onChange={(e) => setEnabled(e.target.checked)}
        />
      </label>

      <label style={labelRow}>
        <span style={labelText}>Starting equity per strategy ($)</span>
        <input
          aria-label="baseline-starting-equity"
          type="number"
          inputMode="numeric"
          value={startingEquity}
          onChange={(e) => setStartingEquity(e.target.value)}
          style={inputStyle}
          min={100}
          step={1000}
        />
      </label>

      <label style={labelRow}>
        <span style={labelText}>Capital tiers (comma-separated $)</span>
        <input
          aria-label="baseline-capital-tiers"
          type="text"
          value={tiersText}
          onChange={(e) => setTiersText(e.target.value)}
          placeholder="5000, 25000, 100000, 500000"
          style={inputStyle}
        />
      </label>

      {errorMsg ? (
        <div
          style={{
            color: "var(--neg)",
            fontSize: "var(--fs-xs)",
          }}
        >
          {errorMsg}
        </div>
      ) : null}

      <div style={{ display: "flex", gap: "var(--sp-2)" }}>
        <button
          type="button"
          onClick={onSave}
          disabled={save.isPending}
          style={primaryBtn}
        >
          {save.isPending ? "SAVING…" : "SAVE"}
        </button>
        <button
          type="button"
          onClick={onReset}
          disabled={!running || reset.isPending}
          style={secondaryBtn}
          title={
            running
              ? "Close + reopen all baseline books"
              : "Baseline must be running to reset"
          }
        >
          {reset.isPending ? "RESETTING…" : "RESET ALL BOOKS"}
        </button>
      </div>

      {save.isSuccess ? (
        <div
          style={{
            color: "var(--pos)",
            fontSize: "var(--fs-xs)",
          }}
        >
          Saved. Restart engine for the new state to take effect.
        </div>
      ) : null}
    </section>
  );
}


const labelRow: React.CSSProperties = {
  display: "grid",
  gridTemplateColumns: "minmax(0, 1fr) 220px",
  alignItems: "center",
  gap: "var(--sp-2)",
};
const labelText: React.CSSProperties = {
  fontSize: "var(--fs-xs)",
  color: "var(--text-secondary)",
};
const inputStyle: React.CSSProperties = {
  background: "var(--bg-panel-elevated)",
  border: "1px solid var(--border-default)",
  borderRadius: "var(--r-sm)",
  color: "var(--text-primary)",
  fontSize: "var(--fs-xs)",
  padding: "4px 8px",
  fontVariantNumeric: "tabular-nums",
};
const primaryBtn: React.CSSProperties = {
  background: "var(--cyan)",
  color: "var(--bg-base)",
  border: "1px solid var(--cyan)",
  borderRadius: "var(--r-sm)",
  padding: "6px 14px",
  fontSize: "var(--fs-xs)",
  fontWeight: 600,
  letterSpacing: "0.08em",
  textTransform: "uppercase",
  cursor: "pointer",
};
const secondaryBtn: React.CSSProperties = {
  background: "transparent",
  color: "var(--text-secondary)",
  border: "1px solid var(--border-default)",
  borderRadius: "var(--r-sm)",
  padding: "6px 14px",
  fontSize: "var(--fs-xs)",
  fontWeight: 600,
  letterSpacing: "0.08em",
  textTransform: "uppercase",
  cursor: "pointer",
};
