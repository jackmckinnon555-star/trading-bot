/**
 * LiveLimitsEditor (P.91 Batch 6) — the operator-editable LIVE risk caps,
 * backed by `GET/PUT /api/risk/live-limits`.
 *
 * Two honesty rules shape this panel:
 *   1. The caps are EQUITY-RELATIVE. The dollar figures are what the
 *      percentages mean at the equity the broker reported just now — they
 *      are recomputed on every order, so they are labelled as a snapshot
 *      and disappear entirely when no live account is readable rather than
 *      being rendered against a guess.
 *   2. Turning shorting OFF is not cosmetic: the backend stands already-
 *      armed shorting strategies DOWN. The control says so before it is
 *      clicked, and the result of the write is reported back.
 */
import { useEffect, useState } from "react";

import { fmtAmount } from "../../lib/format";
import { useLiveLimits, useSetLiveLimits } from "../../lib/hooks/useLiveLimits";
import type { LiveLimits, LiveLimitsUpdate } from "../../types/liveLimits";
import { Pill } from "../primitives";

type NumField = {
  key: keyof LiveLimits;
  label: string;
  hint: string;
  /** percent fields are stored 0..1 but edited as whole percents */
  pct?: boolean;
  step: number;
};

const NUM_FIELDS: NumField[] = [
  {
    key: "max_position_pct",
    label: "Max position",
    hint: "% of live equity in any single position",
    pct: true,
    step: 0.1,
  },
  {
    key: "max_daily_risk_pct",
    label: "Max daily risk",
    hint: "% of live equity you can put at risk in one day",
    pct: true,
    step: 0.1,
  },
  {
    key: "max_risk_pct_per_trade",
    label: "Max risk/trade",
    hint: "% of live equity a single order may risk (entry to stop)",
    pct: true,
    step: 0.05,
  },
  {
    key: "max_concurrent_positions",
    label: "Max concurrent",
    hint: "open real-money positions at once (this install's own book)",
    step: 1,
  },
  {
    key: "max_trades_per_day",
    label: "Max trades/day",
    hint: "real-money entries per day",
    step: 1,
  },
  {
    key: "max_qty_per_trade",
    label: "Max shares/trade",
    hint: "absolute share-count ceiling on a single order",
    step: 1,
  },
];

function shownValue(l: LiveLimits, f: NumField): number {
  const raw = l[f.key] as number;
  return f.pct ? +(raw * 100).toFixed(3) : raw;
}

function toDraft(l: LiveLimits): Record<string, string> {
  const d: Record<string, string> = {};
  for (const f of NUM_FIELDS) d[f.key] = String(shownValue(l, f));
  return d;
}

export function LiveLimitsEditor() {
  const { data, isError, error } = useLiveLimits();
  const save = useSetLiveLimits();
  const [draft, setDraft] = useState<Record<string, string> | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const limits = data?.limits;
  // Re-seed the draft whenever the SERVER's values change (including after
  // our own successful write) — but never mid-edit on an unchanged poll.
  const serverKey = limits ? JSON.stringify(limits) : "";
  useEffect(() => {
    if (limits) setDraft(toDraft(limits));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [serverKey]);

  if (isError) {
    return (
      <Box title="LIVE risk caps">
        <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
          Not available — {(error as Error)?.message ?? "unknown error"}. The
          LIVE caps are wired when the engine is running; nothing is editable
          (or enforced) from this screen while it is not.
        </div>
      </Box>
    );
  }
  if (!data || !limits || !draft) {
    return (
      <Box title="LIVE risk caps">
        <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
          Loading…
        </div>
      </Box>
    );
  }

  const bounds = data.bounds;
  const dirty = NUM_FIELDS.some(
    (f) => draft[f.key] !== String(shownValue(limits, f)),
  );

  const invalid: string[] = [];
  const patch: LiveLimitsUpdate = {};
  for (const f of NUM_FIELDS) {
    const rawStr = draft[f.key] ?? "";
    const n = Number(rawStr);
    if (rawStr.trim() === "" || !Number.isFinite(n)) {
      invalid.push(`${f.label} must be a number`);
      continue;
    }
    const value = f.pct ? n / 100 : Math.round(n);
    const [lo, hi] = bounds[f.key as keyof typeof bounds];
    if (value <= 0 || value < lo || value > hi) {
      invalid.push(
        f.pct
          ? `${f.label} must be between ${(lo * 100).toFixed(2)}% and ${(hi * 100).toFixed(2)}%`
          : `${f.label} must be between ${lo} and ${hi}`,
      );
      continue;
    }
    if (value !== (limits[f.key] as number)) {
      (patch as Record<string, unknown>)[f.key] = value;
    }
  }

  async function commit(body: LiveLimitsUpdate, what: string) {
    setNote(null);
    try {
      const res = await save.mutateAsync(body);
      const stood = (res as unknown as { stood_down?: string[] }).stood_down;
      setNote(
        stood && stood.length
          ? `${what} saved — stood down: ${stood.join(", ")}`
          : `${what} saved.`,
      );
    } catch (e) {
      setNote(`Save failed — ${(e as Error).message}`);
    }
  }

  const eq = data.equity;
  const dollars = data.dollars_at_equity;

  return (
    <Box title="LIVE risk caps">
      <div
        style={{
          fontSize: "10px",
          color: "var(--text-tertiary)",
          lineHeight: 1.45,
          marginBottom: "var(--sp-2)",
        }}
      >
        Equity-relative — the dollar amounts below are what these percentages
        mean at the equity the live account reported just now, and are
        recomputed on every order.
      </div>

      <div style={{ display: "grid", gap: 6 }}>
        {NUM_FIELDS.map((f) => (
          <label
            key={String(f.key)}
            style={{
              display: "grid",
              gridTemplateColumns: "1fr 92px",
              gap: 8,
              alignItems: "center",
              borderTop: "1px solid var(--border-subtle)",
              paddingTop: 5,
            }}
          >
            <span>
              <span
                style={{ color: "var(--text-primary)", fontSize: "var(--fs-xs)" }}
              >
                {f.label}
                {f.pct ? " (%)" : ""}
              </span>
              <span
                style={{
                  display: "block",
                  color: "var(--text-tertiary)",
                  fontSize: "10px",
                  lineHeight: 1.35,
                }}
              >
                {f.hint}
              </span>
            </span>
            <input
              type="number"
              step={f.step}
              value={draft[f.key]}
              aria-label={f.label}
              onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })}
              style={{
                width: "100%",
                textAlign: "right",
                fontFamily: "var(--font-mono)",
                fontSize: "var(--fs-xs)",
              }}
            />
          </label>
        ))}
      </div>

      {dollars && eq ? (
        <div
          style={{
            marginTop: "var(--sp-2)",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
            color: "var(--text-secondary)",
          }}
        >
          At {fmtAmount(eq)} equity: max position{" "}
          {fmtAmount(dollars.max_position_value)} · max daily risk{" "}
          {fmtAmount(dollars.max_daily_dollar_risk)}
        </div>
      ) : (
        <div
          style={{
            marginTop: "var(--sp-2)",
            fontSize: "10px",
            color: "var(--text-tertiary)",
          }}
        >
          No live account equity readable right now, so the dollar values of
          these caps are unknown — the percentages above still bind.
        </div>
      )}

      {invalid.length > 0 && (
        <div
          role="alert"
          style={{
            marginTop: "var(--sp-2)",
            color: "var(--neg)",
            fontSize: "10px",
          }}
        >
          {invalid.join(" · ")}
        </div>
      )}

      <div style={{ display: "flex", gap: 8, marginTop: "var(--sp-2)" }}>
        <button
          type="button"
          disabled={!dirty || invalid.length > 0 || save.isPending}
          onClick={() => void commit(patch, "Limits")}
        >
          {save.isPending ? "Saving…" : "Save limits"}
        </button>
        <button
          type="button"
          disabled={!dirty || save.isPending}
          onClick={() => setDraft(toDraft(limits))}
        >
          Reset
        </button>
      </div>

      <div
        style={{
          marginTop: "var(--sp-3)",
          borderTop: "1px solid var(--border-subtle)",
          paddingTop: "var(--sp-2)",
          display: "grid",
          gap: 8,
        }}
      >
        <ToggleRow
          label="Allow short entries in LIVE"
          on={limits.allow_shorts}
          pending={save.isPending}
          detail={
            limits.allow_shorts
              ? "LIVE can sell short. Turning this OFF also stands down any armed strategy that needs shorting."
              : "LIVE is long-only: SELL entries are vetoed and shorting strategies stay disabled."
          }
          onToggle={() =>
            void commit(
              { allow_shorts: !limits.allow_shorts },
              "Shorting posture",
            )
          }
        />
        <ToggleRow
          label="Enforce the PDT rule"
          on={limits.pdt_rule_active}
          pending={save.isPending}
          detail={
            "Under $25k equity a margin account gets 3 day trades per 5 rolling business days. " +
            "With this on, an intraday entry is refused once that headroom is gone."
          }
          onToggle={() =>
            void commit({ pdt_rule_active: !limits.pdt_rule_active }, "PDT rule")
          }
        />
      </div>

      {note && (
        <div
          role="status"
          style={{
            marginTop: "var(--sp-2)",
            fontSize: "10px",
            color: note.startsWith("Save failed")
              ? "var(--neg)"
              : "var(--text-secondary)",
          }}
        >
          {note}
        </div>
      )}
    </Box>
  );
}

function ToggleRow({
  label,
  detail,
  on,
  pending,
  onToggle,
}: {
  label: string;
  detail: string;
  on: boolean;
  pending: boolean;
  onToggle: () => void;
}) {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "1fr auto",
        gap: 8,
        alignItems: "center",
      }}
    >
      <span>
        <span style={{ color: "var(--text-primary)", fontSize: "var(--fs-xs)" }}>
          {label}
        </span>
        <span
          style={{
            display: "block",
            color: "var(--text-tertiary)",
            fontSize: "10px",
            lineHeight: 1.35,
          }}
        >
          {detail}
        </span>
      </span>
      <button type="button" aria-pressed={on} disabled={pending} onClick={onToggle}>
        {on ? "ON" : "OFF"}
      </button>
    </div>
  );
}

function Box({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div
      style={{
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-3)",
        background: "var(--bg-panel-elevated)",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
          marginBottom: "var(--sp-2)",
        }}
      >
        <span
          className="label"
          style={{
            color: "var(--text-tertiary)",
            letterSpacing: "0.08em",
            fontSize: "var(--fs-xs)",
            textTransform: "uppercase",
          }}
        >
          {title}
        </span>
        <Pill variant="warn">REAL MONEY</Pill>
      </div>
      {children}
    </div>
  );
}
