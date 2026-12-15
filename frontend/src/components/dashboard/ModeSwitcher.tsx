/**
 * ModeSwitcher — interactive header pill that drives /api/mode/{x}.
 *
 * Click the current-mode pill → dropdown with three options. Selecting
 * a different mode triggers a soft-restart of the broker stack (the
 * existing `/api/mode/{demo,paper,live}` endpoints handle this). The
 * UI re-fetches every query on success.
 *
 * NOTE: PAPER works out of the box — the app ships with a built-in
 * shared Alpaca paper key. A key saved in Settings takes precedence
 * (your own paper account); LIVE always requires your own keys
 * because the built-in key is paper-only.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useBaselineState } from "../../lib/hooks/useBaseline";
import { useMode, useSwitchMode } from "../../lib/hooks/useMode";
import { fireMilestone } from "../../lib/milestones";
import { toast } from "../../lib/toast";
import type { Mode } from "../../types/mode";
import { ConfirmModal } from "../chrome/ConfirmModal";

/**
 * P.91 — the Ctrl-K "Switch mode → LIVE" command dispatches this event
 * instead of POSTing straight to /api/mode/live, so BOTH entry points go
 * through the same typed-confirm modal + the same `can_live` gate.
 */
export const CONFIRM_LIVE_SWITCH_EVENT = "tra:confirm-live-switch";
export const LIVE_TYPED_CONFIRM = "LIVE";

const MODE_LABELS: Record<Mode, { label: string; color: string; tip: string }> = {
  DEMO: {
    label: "DEMO",
    color: "var(--amber)",
    // P.46.C.5 — surface the DEMO universe caveat directly on hover.
    // P.49 — DEMO now runs on a built-in real-time Alpaca data feed.
    tip:
      "Virtual fills on real-time market data (built-in Alpaca feed). " +
      "Runs a multi-asset universe — mega/growth caps, small-cap runners, " +
      "and sector + cross-asset ETFs; results may not generalize to broader " +
      "markets. Safe to leave running 24/7.",
  },
  PAPER: {
    label: "PAPER",
    color: "var(--info, #4a9eff)",
    tip:
      "Real Alpaca paper account — works out of the box via the built-in " +
      "shared paper key. Add your own key in Settings to trade your own " +
      "paper account.",
  },
  LIVE: {
    label: "LIVE",
    color: "var(--neg)",
    // P.91 — honest copy: five gates to CONNECT (LIVE trading enabled,
    // verified LIVE-account key, quiz, no kill flag, usable account);
    // every gate on each real-money ORDER (+ "armed for today").
    tip:
      "Real money. Connect only after your LIVE-account key is verified, the " +
      "quiz is passed and LIVE trading is enabled; every order also needs " +
      "today's arm. Every strategy starts OFF in LIVE.",
  },
};

export function ModeSwitcher() {
  // P.96 B1 — three-state: blocked / loading / backend-unreachable used to
  // collapse into one silent grey row (`canLive` is false whenever `mode`
  // is undefined, and the Blocked line only rendered with a non-empty
  // blocker list — so the no-data case showed NO reason at all).
  const { data: mode, isLoading: modeLoading, isError: modeError } = useMode();
  const switcher = useSwitchMode();
  const baselineQ = useBaselineState({ failFast: true });
  const baselineOn = baselineQ.data?.enabled === true;
  const [open, setOpen] = useState(false);
  const [switchToast, setSwitchToast] = useState<null | {
    target: Mode;
    accountHint: string | null;
  }>(null);
  // P.91 — the LIVE switch runs through a typed-confirm modal ("LIVE").
  const [liveConfirmOpen, setLiveConfirmOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  // Auto-dismiss the toast after 5 seconds.
  useEffect(() => {
    if (!switchToast) return;
    const t = setTimeout(() => setSwitchToast(null), 5000);
    return () => clearTimeout(t);
  }, [switchToast]);

  useEffect(() => {
    function onClickOutside(e: MouseEvent) {
      if (!open) return;
      if (ref.current && !ref.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    function onEsc(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onClickOutside);
    document.addEventListener("keydown", onEsc);
    return () => {
      document.removeEventListener("mousedown", onClickOutside);
      document.removeEventListener("keydown", onEsc);
    };
  }, [open]);

  const current: Mode = (mode?.current as Mode) ?? "DEMO";
  const meta = MODE_LABELS[current];
  const canLive = mode?.can_live === true;
  const liveBlockers: string[] = mode?.blockers?.live ?? [];

  const doSwitch = useCallback(
    async (target: Mode) => {
      try {
        const result = await switcher.mutateAsync(target);
        // The mode endpoint usually returns { ok, current, account } — surface
        // anything broker-y in the toast so the operator sees what changed.
        const account =
          (result as unknown as { account?: string; account_id?: string })?.account ??
          (result as unknown as { account?: string; account_id?: string })?.account_id ??
          null;
        setSwitchToast({ target, accountHint: account });
        // P.41.C N2 — first time the operator unlocks PAPER, point them
        // at Strategy Lab so they know what to do next.
        if (target === "PAPER") {
          window.setTimeout(() => fireMilestone("paper-unlock"), 600);
        }
        if (target === "LIVE") {
          // P.103 (G4) — arming is in Strategy Lab (the Go LIVE panel has no
          // per-strategy switch); real-money orders also need the day armed.
          toast.warn(
            "Connected to your LIVE account. Every strategy is OFF in LIVE — " +
              "arm each one from Strategy Lab when you are ready; real-money " +
              "orders also need 'Arm for today' in the Go LIVE panel each trading day.",
          );
        }
      } catch (e) {
        // P.91 — a structured 409 (`{error, blockers}`) is flattened by
        // api.ts; render it as a toast (an alert() blocked the UI and
        // swallowed the detail from Ctrl-K).
        const detail = (e as Error)?.message ?? "see /api/mode";
        const hint =
          target === "LIVE"
            ? "LIVE requires your own verified LIVE-account Alpaca key (Settings → Credentials → LIVE account) plus the Go LIVE gates."
            : "PAPER works out of the box (built-in shared paper key).";
        // P.96 B1 — ONE notification. The toast + a blocking window.alert
        // both fired for the same 409 (two dismissals for one event).
        toast.error(`Mode switch failed: ${detail} ${hint}`);
      }
    },
    [switcher],
  );

  const requestLive = useCallback(() => {
    // P.96 B1 — the LOCKED row is clickable now (a disabled control that
    // swallowed clicks read as a broken app — the operator's exact report).
    // Both entry points (dropdown click + the Ctrl-K event) land here: when
    // blocked, refuse with the blockers AND route the operator to the
    // Go LIVE panel that fixes them. The GATE itself is unchanged — this
    // never opens the confirm modal and never POSTs while `canLive` is
    // false.
    if (!canLive) {
      toast.warn(
        liveBlockers.length
          ? `LIVE is blocked: ${liveBlockers.join(" · ")}`
          : "LIVE is blocked — open the Go LIVE panel to see the gates.",
      );
      // Mirrors commands.ts's live-readiness entry without importing it:
      // open the settings drawer, then focus the Go LIVE panel.
      window.dispatchEvent(
        new CustomEvent("tra:open-drawer", { detail: "settings" }),
      );
      window.dispatchEvent(
        new CustomEvent("tra:settings-focus", { detail: "live-readiness" }),
      );
      return;
    }
    setLiveConfirmOpen(true);
  }, [canLive, liveBlockers]);

  // P.107 — leaving a mode does NOT flatten. Every exit path downstream is
  // mode-scoped (the max-hold sweep, the 15:55 flatten, KILL, the
  // reconciler), so a row left open in the mode being left is managed by
  // nothing here afterwards: only the broker-side bracket legs remain, and
  // an intraday bracket's legs are day orders that expire at the close.
  // The switch is never BLOCKED — refusing the way out of LIVE would be
  // its own hazard — but it is no longer silent.
  const [leaveConfirm, setLeaveConfirm] = useState<Mode | null>(null);
  const openHere = mode?.open_positions;
  const wouldAbandon =
    !!openHere && openHere.count > 0 && !openHere.virtual;

  const onPick = async (target: Mode) => {
    setOpen(false);
    if (target === current) return;
    if (target === "LIVE") {
      requestLive();
      return;
    }
    if (wouldAbandon) {
      setLeaveConfirm(target);
      return;
    }
    await doSwitch(target);
  };

  // P.91 — Ctrl-K "Switch mode → LIVE" routes through the SAME modal.
  useEffect(() => {
    const onEvt = () => requestLive();
    window.addEventListener(CONFIRM_LIVE_SWITCH_EVENT, onEvt);
    return () => window.removeEventListener(CONFIRM_LIVE_SWITCH_EVENT, onEvt);
  }, [requestLive]);

  return (
    <div
      ref={ref}
      data-tour="mode-pill"
      style={{
        position: "relative",
        display: "inline-flex",
        alignItems: "center",
        gap: 8,
        // P.41.L — chip MUST stay visible at every viewport. Without
        // flex-shrink: 0 the parent header's flex layout would
        // compress the chip when the right side runs out of room
        // (operators reported "Demo mode, paper mode" getting cut off).
        flexShrink: 0,
        whiteSpace: "nowrap",
      }}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        title={meta.tip}
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: 6,
          padding: "4px 10px",
          background: "transparent",
          color: meta.color,
          border: `1px solid ${meta.color}`,
          fontSize: "var(--fs-xs)",
          letterSpacing: "0.12em",
          fontWeight: 700,
          fontFamily: "var(--font-mono)",
          borderRadius: "var(--r-sm)",
          textTransform: "uppercase",
          cursor: "pointer",
          // P.41.L — button must not shrink under header pressure.
          flexShrink: 0,
          whiteSpace: "nowrap",
        }}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`Mode: ${meta.label}. Click to change trading mode.`}
      >
        {meta.label}
        <span style={{ opacity: 0.6 }}>▾</span>
      </button>
      {baselineOn ? (
        <Link
          to="/baseline"
          data-testid="baseline-chip"
          title="BASELINE parallel subsystem is running. Click to view weekly reports."
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 4,
            padding: "3px 8px",
            color: "var(--cyan)",
            border: "1px solid var(--cyan)",
            fontSize: "10px",
            letterSpacing: "0.12em",
            fontWeight: 700,
            fontFamily: "var(--font-mono)",
            borderRadius: "var(--r-sm)",
            textTransform: "uppercase",
            background: "var(--cyan-dim, rgba(74, 214, 255, 0.08))",
            textDecoration: "none",
          }}
        >
          BASELINE ON
        </Link>
      ) : null}
      {switchToast ? (
        <div
          role="status"
          aria-live="polite"
          style={{
            position: "absolute",
            top: "calc(100% + 4px)",
            // P.44.A — anchor LEFT, not right. The ModeSwitcher sits
            // near the top-left of the header; `right: 0` extends the
            // panel leftward off the viewport edge where
            // `.app-shell { overflow: hidden }` clips it. `left: 0`
            // opens it rightward into open header space.
            left: 0,
            background: "var(--bg-panel-elevated)",
            border: `1px solid ${MODE_LABELS[switchToast.target].color}`,
            borderLeftWidth: 3,
            borderRadius: "var(--r-sm)",
            padding: "8px 10px",
            minWidth: 240,
            zIndex: 60,
            boxShadow: "0 4px 12px rgba(0,0,0,0.35)",
            display: "flex",
            flexDirection: "column",
            gap: 2,
          }}
        >
          <span
            style={{
              color: MODE_LABELS[switchToast.target].color,
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
              letterSpacing: "0.10em",
              textTransform: "uppercase",
              fontWeight: 700,
            }}
          >
            ✓ Switched to {MODE_LABELS[switchToast.target].label}
          </span>
          <span style={{ color: "var(--text-secondary)", fontSize: "11px" }}>
            {switchToast.accountHint
              ? `Now using ${switchToast.accountHint}.`
              : MODE_LABELS[switchToast.target].tip}
          </span>
        </div>
      ) : null}
      {open && (
        <div
          role="listbox"
          style={{
            position: "absolute",
            top: "calc(100% + 4px)",
            // P.44.A — anchor LEFT (see the toast comment above): the
            // 220px menu was anchored `right: 0` and ran off the left
            // viewport edge. zIndex bumped 50 -> 110 so it clears any
            // drawer / section-TOC overlay.
            left: 0,
            background: "var(--bg-panel-elevated)",
            border: "1px solid var(--border-default)",
            borderRadius: "var(--r-sm)",
            minWidth: 220,
            zIndex: 110,
            padding: 4,
            boxShadow: "0 4px 12px rgba(0,0,0,0.35)",
          }}
        >
          {(Object.keys(MODE_LABELS) as Mode[]).map((m) => {
            const opt = MODE_LABELS[m];
            const active = m === current;
            // P.96 B1 — LIVE renders LOCKED (dimmed, 🔒) until the shared
            // lock says the operator may connect, but the row is
            // CLICKABLE: clicking routes through requestLive, which refuses
            // with the blockers AND opens the Go LIVE panel. Only an
            // in-flight switch disables the row. The gate itself is
            // unchanged (requestLive never POSTs while canLive is false).
            const liveLocked = m === "LIVE" && !canLive && !active;
            const liveStatus = !liveLocked
              ? null
              : modeLoading
                ? "checking the LIVE gates…"
                : modeError
                  ? "can't reach the backend — mode gates unknown"
                  : liveBlockers.length
                    ? `Blocked: ${liveBlockers.join(" · ")}`
                    : "Locked — open the Go LIVE panel to see the gates.";
            const optTitle =
              liveLocked && liveStatus ? `LIVE locked: ${liveStatus}` : opt.tip;
            return (
              <button
                key={m}
                type="button"
                role="option"
                aria-selected={active}
                aria-disabled={liveLocked || undefined}
                data-testid={`mode-option-${m.toLowerCase()}`}
                title={optTitle}
                onClick={() => onPick(m)}
                disabled={switcher.isPending}
                style={{
                  opacity: liveLocked ? 0.55 : 1,
                  display: "flex",
                  alignItems: "flex-start",
                  flexDirection: "column",
                  width: "100%",
                  padding: "8px 10px",
                  background: active ? "var(--bg-panel)" : "transparent",
                  border: "none",
                  textAlign: "left",
                  cursor: "pointer",
                  borderRadius: "var(--r-sm)",
                }}
              >
                <span
                  style={{
                    color: opt.color,
                    fontSize: "var(--fs-xs)",
                    letterSpacing: "0.12em",
                    fontWeight: 700,
                    textTransform: "uppercase",
                    fontFamily: "var(--font-mono)",
                  }}
                >
                  {liveLocked ? "🔒 " : null}
                  {opt.label}
                  {active && (
                    <span style={{ marginLeft: 6, color: "var(--text-tertiary)", fontWeight: 400 }}>
                      • current
                    </span>
                  )}
                </span>
                <span
                  style={{
                    color: "var(--text-tertiary)",
                    fontSize: "var(--fs-xs)",
                    lineHeight: "var(--lh-snug, 1.3)",
                    marginTop: 2,
                  }}
                >
                  {opt.tip}
                  {liveLocked && liveStatus ? (
                    <span
                      data-testid="live-blockers"
                      style={{ display: "block", marginTop: 4, color: "var(--neg)" }}
                    >
                      {liveStatus}
                    </span>
                  ) : null}
                  {liveLocked ? (
                    <span
                      data-testid="live-open-golive"
                      style={{ display: "block", marginTop: 2, color: "var(--cyan)" }}
                    >
                      Open Go LIVE →
                    </span>
                  ) : null}
                </span>
              </button>
            );
          })}
        </div>
      )}
      <ConfirmModal
        open={liveConfirmOpen}
        title="Connect to your LIVE account?"
        destructive
        requireTypedText={LIVE_TYPED_CONFIRM}
        confirmLabel="CONNECT LIVE"
        body={
          <>
            <p style={{ margin: "0 0 var(--sp-2)" }}>
              This connects the app to your <b>real-money</b> Alpaca account. The
              book reconciles against it and the dashboard reads real equity.
            </p>
            <p style={{ margin: "0 0 var(--sp-2)" }}>
              <b>Nothing trades yet:</b> every strategy starts OFF in LIVE. Each
              one is enabled individually from the Go LIVE panel, and every
              real-money order still requires EVERY gate (including today's
              arm).
            </p>
            <p style={{ margin: 0, color: "var(--text-tertiary)" }}>
              Past performance is not indicative of future results. Nothing here
              is a proven edge.
            </p>
          </>
        }
        onConfirm={() => {
          setLiveConfirmOpen(false);
          void doSwitch("LIVE");
        }}
        onCancel={() => setLiveConfirmOpen(false)}
      />
      {/* P.107 — see `wouldAbandon` above. */}
      <ConfirmModal
        open={leaveConfirm !== null}
        title={`Leave ${current} with ${openHere?.count ?? 0} position${
          (openHere?.count ?? 0) === 1 ? "" : "s"
        } still open?`}
        destructive
        confirmLabel={`Switch to ${leaveConfirm ?? ""} anyway`}
        body={
          <>
            <p style={{ margin: "0 0 var(--sp-2)" }} data-testid="leave-mode-symbols">
              Still open in {current}:{" "}
              <b>{(openHere?.symbols ?? []).join(", ") || "—"}</b>.
            </p>
            <p style={{ margin: "0 0 var(--sp-2)" }}>
              Switching does <b>not</b> close them. Once the app is running{" "}
              {leaveConfirm}, it stops managing them entirely — the max-hold
              exit, the end-of-day flatten and the kill switch all only act on
              the mode in use.
            </p>
            <p style={{ margin: 0, color: "var(--text-tertiary)" }}>
              Only the stop and target orders already at your broker will
              remain, and an intraday position&apos;s legs expire at the close.
              Close them at your broker first, or switch back to {current} to
              manage them here.
            </p>
          </>
        }
        onConfirm={() => {
          const target = leaveConfirm;
          setLeaveConfirm(null);
          if (target) void doSwitch(target);
        }}
        onCancel={() => setLeaveConfirm(null)}
      />
    </div>
  );
}
