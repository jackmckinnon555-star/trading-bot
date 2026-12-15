/**
 * LiveReadinessPanel (P.91 Batch 6) — "Go LIVE".
 *
 * One surface that answers, honestly, what is between this operator and real
 * money: every gate with the action that satisfies each, the broker
 * account they would actually trade, what the percentage limits mean in
 * dollars, PDT headroom for a sub-$25k margin account, and — per strategy —
 * whether it may be enabled in LIVE and why not.
 *
 * Two rules this component must never break:
 *   1. It never claims readiness it cannot prove. A block the backend could
 *      not read renders as "unknown" with the reason, never as a number and
 *      never as green.
 *   2. The per-strategy verdict is the PAPER-CONSISTENCY gate — 30 days,
 *      30 trades, realized Sharpe >= 0.5x backtest, backtest >= 0.5 — and it
 *      is labelled that way. It is NOT an edge claim, nothing here has
 *      cleared DSR >= 0.95, and every Sharpe is shown with its n.
 *
 * It renders in every mode on purpose: a PAPER operator should be able to see
 * the whole path before switching, not discover it afterwards.
 */
import { useState } from "react";

import { ConfirmModal } from "../chrome/ConfirmModal";
import { Pill } from "../primitives";
import { fmtAmount, fmtDateTimeLocal, fmtMoney } from "../../lib/format";
// P.107 — one plain-English table for the promotion gate's reason codes,
// shared with EnableStrategyConfirm. This panel printed the raw identifiers.
import { reasonText } from "../../lib/promotionReasons";
import {
  useArmToday,
  useClearKillFlag,
  useDisarm,
  useLiveQuiz,
  useLiveReadiness,
  useSetLiveTradingEnabled,
  useStartEngine,
  useSubmitQuiz,
} from "../../lib/hooks/useLiveReadiness";
import type {
  ReadinessGate,
  ReadinessStrategyRow,
} from "../../types/liveReadiness";

const ENABLE_LIVE_PHRASE = "ENABLE LIVE";

function focusSetting(field: string) {
  window.dispatchEvent(
    new CustomEvent("tra:settings-focus", { detail: field }),
  );
}

const label: React.CSSProperties = {
  fontSize: "var(--fs-xs)",
  color: "var(--text-tertiary)",
};

/** Small "unknown, and here's why" cell — never a fabricated number. */
function Unknown({ why }: { why?: string | null }) {
  return (
    <span style={{ ...label, fontFamily: "var(--font-sans)", fontStyle: "italic" }}>
      unknown{why ? ` — ${why}` : ""}
    </span>
  );
}

function GateRow({
  gate,
  action,
  hintOverride,
}: {
  gate: ReadinessGate;
  action?: React.ReactNode;
  /**
   * P.107 — the evaluator's hint describes the CONDITION, which for the
   * account gate is a set of broker facts the operator cannot influence.
   * When the real next step is a different gate, say that instead.
   */
  hintOverride?: string | null;
}) {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "auto 1fr auto",
        gap: 8,
        alignItems: "center",
        padding: "6px 0",
        borderBottom: "1px solid var(--border-subtle)",
      }}
    >
      {/* P.105 D — "could not be read" is not "off". Both fail closed, but
          rendering them identically is how an operator who enabled LIVE
          yesterday concludes the setting reverted itself overnight. */}
      <Pill variant={gate.passing ? "ok" : gate.unreadable ? "err" : "warn"}>
        {gate.passing ? "PASS" : gate.unreadable ? "ERROR" : "TODO"}
      </Pill>
      <div style={{ minWidth: 0 }}>
        <div style={{ fontSize: "var(--fs-sm)" }}>{gate.label}</div>
        {/* P.91 Batch 7 review — `detail` is the evaluator's own reading of
            this gate (the kill flag's tier + reason + expiry). Render it
            whether or not the gate passes: an expired-but-present flag is a
            passing gate the operator still wants explained. */}
        {gate.detail ? <div style={label}>{gate.detail}</div> : null}
        {!gate.passing && (hintOverride ?? gate.hint) ? (
          <div style={label}>{hintOverride ?? gate.hint}</div>
        ) : null}
        {!gate.required_for_connect ? (
          <div style={label}>
            Needed for every real-money order — not to connect.
          </div>
        ) : null}
      </div>
      <div>{action ?? null}</div>
    </div>
  );
}

/**
 * P.106 — the setup PATH.
 *
 * The seven checks are evaluated in a fixed order that has nothing to do
 * with the order a person does them in, two of them are satisfied by a
 * single action, two are "nothing is wrong" states rather than tasks, and
 * the one thing that will stop you at the very end — a verified alert
 * channel — is not a check at all. Shown as a flat list of seven equal
 * rows, the operator could not tell what to do first and repeatedly had to
 * ask a human. This turns it into numbered steps with exactly ONE next
 * action visible at a time.
 *
 * It reads the same payload and changes no gate. A step is "done" only when
 * the evaluator says its check passes.
 */
interface SetupStep {
  id: string;
  title: string;
  why: string;
  done: boolean;
  /** Rendered only while this is the current step — one thing to click. */
  action?: React.ReactNode;
  /** Shown under the title once this is the current step. */
  detail?: string | null;
}

function StepRow({
  n,
  step,
  state,
}: {
  n: number;
  step: SetupStep;
  state: "done" | "current" | "later";
}) {
  const dim = state === "later";
  return (
    <div
      data-testid={`setup-step-${step.id}`}
      data-state={state}
      style={{
        display: "grid",
        gridTemplateColumns: "22px 1fr auto",
        gap: 10,
        alignItems: "start",
        padding: state === "current" ? "10px 10px" : "6px 10px",
        borderRadius: "var(--r-sm)",
        background:
          state === "current" ? "var(--bg-panel-elevated)" : "transparent",
        border:
          state === "current"
            ? "1px solid var(--cyan)"
            : "1px solid transparent",
        opacity: dim ? 0.45 : 1,
      }}
    >
      <div
        aria-hidden
        style={{
          width: 22,
          height: 22,
          borderRadius: "50%",
          display: "grid",
          placeItems: "center",
          fontSize: "var(--fs-xs)",
          fontFamily: "var(--font-mono)",
          background: step.done ? "var(--pos)" : "transparent",
          border: step.done ? "none" : "1px solid var(--border-subtle)",
          color: step.done ? "var(--bg-base)" : "var(--text-secondary)",
        }}
      >
        {step.done ? "✓" : n}
      </div>
      <div style={{ minWidth: 0 }}>
        <div
          style={{
            fontSize: "var(--fs-sm)",
            fontWeight: state === "current" ? 600 : 400,
            color: step.done ? "var(--text-secondary)" : "var(--text-primary)",
          }}
        >
          {step.title}
        </div>
        {state === "current" ? (
          <>
            <div style={{ ...label, fontFamily: "var(--font-sans)" }}>
              {step.why}
            </div>
            {step.detail ? <div style={label}>{step.detail}</div> : null}
          </>
        ) : null}
      </div>
      <div>{state === "current" ? step.action ?? null : null}</div>
    </div>
  );
}

/**
 * P.107 — the account-probe stamp, in words, with its expiry.
 *
 * This block used to interpolate the raw ISO straight into a sentence:
 * "verified snapshot · 2026-09-21T14:03:52.118431+00:00 — not a live read".
 * Unreadable to a non-developer, and misleading on a machine that is not on
 * UTC — which matters, because `LIVE_PROFILE_MAX_AGE_S` expires that stamp
 * after 24 hours. The realistic sequence is: set everything up in the
 * evening, see CAN CONNECT, come back the next morning and be refused by a
 * gate that was green at bedtime, with nothing in the app distinguishing
 * that from "my setup reverted". Now it counts down, and offers the renewal.
 */
function AccountStampAge({
  asOf,
  ageS,
  maxAgeS,
  onRenew,
}: {
  asOf: string | null;
  ageS?: number | null;
  maxAgeS?: number | null;
  onRenew: () => void;
}) {
  // Prefer the backend's own age; fall back to the stamp when an older
  // backend does not send one. No constant is hardcoded here — without
  // `max_age_s` the countdown is simply omitted rather than guessed.
  const parsed = asOf ? Date.parse(asOf) : NaN;
  const derived =
    ageS != null
      ? ageS
      : Number.isFinite(parsed)
        ? Math.max(0, (Date.now() - parsed) / 1000)
        : null;

  const words = (s: number): string => {
    if (s < 90) return "just now";
    if (s < 5400) return `${Math.round(s / 60)} minutes ago`;
    if (s < 172800) return `${Math.round(s / 3600)} hours ago`;
    return `${Math.round(s / 86400)} days ago`;
  };

  const remaining =
    derived != null && maxAgeS != null ? Math.max(0, maxAgeS - derived) : null;
  const stale = remaining != null && maxAgeS != null && remaining <= 0;
  const soon =
    remaining != null && maxAgeS != null && remaining > 0 && derived! > 0.75 * maxAgeS;

  return (
    <span data-testid="account-stamp-age">
      {derived == null
        ? `verified snapshot${asOf ? ` · ${fmtDateTimeLocal(asOf)}` : ""}`
        : `verified ${words(derived)}`}
      {asOf && derived != null ? ` (${fmtDateTimeLocal(asOf)})` : ""} — not a
      live read.
      {remaining != null ? (
        <>
          {" "}
          <span
            data-testid="account-stamp-expiry"
            style={{ color: stale || soon ? "var(--warn)" : undefined }}
          >
            {stale
              ? "This check has EXPIRED — the mode switch to LIVE will refuse until you renew it."
              : remaining < 5400
                ? `Expires in ${Math.round(remaining / 60)} minutes.`
                : `Expires in ${Math.round(remaining / 3600)} hours.`}
          </span>
        </>
      ) : null}
      {stale || soon ? (
        <>
          {" "}
          <button
            type="button"
            data-testid="account-stamp-renew"
            onClick={onRenew}
            style={{
              background: "none",
              border: "none",
              padding: 0,
              color: "var(--cyan)",
              cursor: "pointer",
              textDecoration: "underline",
            }}
          >
            Renew now
          </button>
        </>
      ) : null}
    </span>
  );
}

function StrategyRow({ row }: { row: ReadinessStrategyRow }) {
  const v = row.verdict || {};
  // P.91 release review — the backend emits `{paper:{...}, backtest:{...}}`
  // (promotion_inputs.record_summary). This used to read a flat shape that
  // never existed, so every row claimed "No closed paper trades recorded
  // yet" regardless of the real record — the exact kind of false negative
  // this panel exists to prevent.
  const paperRec = v.record?.paper || {};
  const btRec = v.record?.backtest || null;
  const structural = v.structural_blockers || [];
  const gateReasons = v.gate?.reasons || [];

  let state: { variant: "ok" | "warn" | "err" | "neutral"; text: string };
  if (v.error) state = { variant: "neutral", text: "UNKNOWN" };
  else if (row.enabled) state = { variant: "ok", text: "ENABLED" };
  else if (structural.length) state = { variant: "err", text: "REFUSED" };
  else if (v.can_enable_without_override) state = { variant: "ok", text: "ELIGIBLE" };
  else state = { variant: "warn", text: "NOT YET" };

  return (
    <div
      style={{
        padding: "8px 0",
        borderBottom: "1px solid var(--border-subtle)",
      }}
    >
      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
        <Pill variant={state.variant}>{state.text}</Pill>
        <span style={{ fontFamily: "var(--font-mono)", fontSize: "var(--fs-sm)" }}>
          {row.strategy_id}
        </span>
        {row.timeframe ? <span style={label}>{row.timeframe}</span> : null}
        {row.requires_shorting ? <Pill variant="err">SHORTING</Pill> : null}
        {row.requires_options_routing ? <Pill variant="err">OPTIONS</Pill> : null}
      </div>

      {v.error ? (
        <div style={label}>
          Verdict unavailable ({v.error}) — this row could not be evaluated.
        </div>
      ) : (
        <>
          <div style={label}>
            {!paperRec.n ? (
              <>No closed paper trades recorded yet.</>
            ) : (
              <>
                n={paperRec.n} · realized Sharpe{" "}
                {paperRec.realized_sharpe_per_trade == null
                  ? "not computable yet"
                  : paperRec.realized_sharpe_per_trade.toFixed(3)}{" "}
                (per trade, n={paperRec.n}) · backtest{" "}
                {btRec?.sharpe_net == null
                  ? "none recorded"
                  : `${btRec.sharpe_net.toFixed(2)} annualized`}
                {btRec?.dsr == null ? null : <> · DSR {btRec.dsr.toFixed(2)}</>}
                {btRec?.verdict ? <> · {btRec.verdict}</> : null}
                {paperRec.total_pnl == null ? null : (
                  <> · {fmtMoney(paperRec.total_pnl)}</>
                )}
              </>
            )}
          </div>
          {structural.length ? (
            <div style={{ ...label, color: "var(--neg)" }}>
              Refused: {structural.map(reasonText).join("; ")}
            </div>
          ) : null}
          {!row.enabled && !structural.length && gateReasons.length ? (
            // P.107 — this printed the backend's raw identifiers ("Not yet:
            // insufficient_paper_days; realized_sharpe_below_ratio"). The
            // plain-English table already existed inside
            // EnableStrategyConfirm; it is now shared so the two surfaces
            // that describe the same verdict cannot drift.
            <div style={label}>
              Not yet: {gateReasons.map(reasonText).join("; ")}
            </div>
          ) : null}
          {row.enabled && row.ramp ? (
            <div style={label}>
              Ramp week {row.ramp.week ?? "?"} ·{" "}
              {row.ramp.current_pct == null
                ? "no cap"
                : `${(row.ramp.current_pct * 100).toFixed(2)}% risk cap`}
              {row.ramp.paused ? " · PAUSED" : ""}
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}

/**
 * The five-question live-trading quiz (gate 4).
 *
 * Answers are graded SERVER-side and never leave it — the client only ever
 * sees the questions and a pass/fail with a per-question correct flag. That
 * is deliberate: a quiz whose answer key ships to the browser is theatre.
 */
function QuizModal({ onClose }: { onClose: () => void }) {
  const q = useLiveQuiz({ enabled: true });
  const submit = useSubmitQuiz();
  const [answers, setAnswers] = useState<Record<string, string>>({});
  // P.107 — keep the WHOLE response. It used to be destructured down to
  // {passed, correct, total}, discarding `results` — which is where the
  // backend puts which questions were wrong AND the explanation for each
  // (live_quiz.grade's docstring calls it "the LEARNING material"). The
  // grader is an exact match after lowercasing and stripping spaces, so an
  // operator who knows the material can fail repeatedly on formatting with
  // zero feedback, on a gate that blocks real money.
  const [result, setResult] = useState<{
    passed: boolean;
    correct: number;
    total: number;
    results: Array<{ id: string; correct: boolean; explain?: string }>;
  } | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const questions = q.data?.questions ?? [];
  const answered =
    questions.length > 0 && questions.every((x) => (answers[x.id] ?? "").trim());
  const verdictFor = (id: string) => result?.results?.find((r) => r.id === id);

  const onSubmit = async () => {
    setErr(null);
    try {
      const out = await submit.mutateAsync(answers);
      setResult({
        passed: out.passed,
        correct: out.correct,
        total: out.total,
        results: out.results ?? [],
      });
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not submit the quiz.");
    }
  };

  return (
    <ConfirmModal
      open
      title="Live-trading quiz"
      confirmLabel={result?.passed ? "Done" : "Submit answers"}
      cancelLabel="Close"
      body={
        <div style={{ maxHeight: "50vh", overflowY: "auto" }}>
          {q.isError ? (
            <p role="alert" style={{ color: "var(--neg)" }}>
              Could not load the questions.
            </p>
          ) : null}
          {questions.length === 0 && !q.isError ? <p>Loading questions…</p> : null}

          {/* P.107 — the format rule was fetched on every open and never
              rendered, while the grader is an exact string match. */}
          {questions.length > 0 ? (
            <p data-testid="quiz-note" style={label}>
              {q.data?.note ??
                "Type every answer exactly. Case and spaces are ignored."}{" "}
              Every answer is a short number or a single word — the shape is
              given under each box.
              {q.data?.validity_days
                ? ` Passing keeps this check green for ${q.data.validity_days} days.`
                : ""}
            </p>
          ) : null}

          {questions.map((x, i) => {
            const v = verdictFor(x.id);
            const blank = !(answers[x.id] ?? "").trim();
            return (
              <div key={x.id} style={{ marginBottom: 10 }}>
                <label
                  htmlFor={`quiz-${x.id}`}
                  style={{ display: "block", fontSize: "var(--fs-sm)" }}
                >
                  {v ? (
                    <span
                      data-testid={`quiz-mark-${x.id}`}
                      style={{
                        color: v.correct ? "var(--pos)" : "var(--neg)",
                        fontFamily: "var(--font-mono)",
                      }}
                    >
                      {v.correct ? "✓ " : "✗ "}
                    </span>
                  ) : null}
                  {i + 1}. {x.q}
                </label>
                <input
                  id={`quiz-${x.id}`}
                  type="text"
                  value={answers[x.id] ?? ""}
                  onChange={(e) =>
                    setAnswers((a) => ({ ...a, [x.id]: e.target.value }))
                  }
                  style={{
                    width: "100%",
                    boxSizing: "border-box",
                    // P.107 — a blank box is why Submit did nothing. Mark it.
                    borderColor: blank
                      ? "var(--warn)"
                      : v && !v.correct
                        ? "var(--neg)"
                        : undefined,
                  }}
                />
                {x.hint ? (
                  <div style={label}>Format: {x.hint}</div>
                ) : null}
                {/* The backend scopes `explain` to WRONG answers only, so
                    rendering it leaks nothing about the ones you got right. */}
                {v && !v.correct && v.explain ? (
                  <div
                    data-testid={`quiz-explain-${x.id}`}
                    style={{ ...label, color: "var(--warn)" }}
                  >
                    {v.explain}
                  </div>
                ) : null}
              </div>
            );
          })}
          {result ? (
            <p
              style={{
                color: result.passed ? "var(--pos)" : "var(--warn)",
                fontSize: "var(--fs-sm)",
              }}
            >
              {result.correct} of {result.total} correct —{" "}
              {result.passed
                ? "passed. The quiz gate is now satisfied."
                : "not passed. All five must be correct. The ones marked ✗ show what the right answer means — fix those and submit again."}
            </p>
          ) : null}
          {/* P.107 — "Submit answers" was a fully-enabled button that did
              NOTHING while any box was blank: no error, no highlight, no
              disabled state. To a non-developer that is the app hanging. */}
          {!answered && !result?.passed && questions.length > 0 ? (
            <p role="status" data-testid="quiz-incomplete" style={label}>
              Answer all {questions.length} questions to submit.
            </p>
          ) : null}
          {err ? (
            <p role="alert" style={{ color: "var(--neg)" }}>
              {err}
            </p>
          ) : null}
        </div>
      }
      onConfirm={() => {
        if (result?.passed) onClose();
        else if (answered) void onSubmit();
      }}
      onCancel={onClose}
    />
  );
}


export function LiveReadinessPanel(): JSX.Element {
  const q = useLiveReadiness();
  const arm = useArmToday();
  const disarm = useDisarm();
  const setEnabled = useSetLiveTradingEnabled();
  const clearKill = useClearKillFlag();
  const startEngine = useStartEngine();
  const [confirmEnable, setConfirmEnable] = useState(false);
  const [confirmClearKill, setConfirmClearKill] = useState(false);
  const [confirmStart, setConfirmStart] = useState(false);
  const [showStrategies, setShowStrategies] = useState(false);
  const [showQuiz, setShowQuiz] = useState(false);
  const [showAllChecks, setShowAllChecks] = useState(false);
  const [showDetails, setShowDetails] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const d = q.data;

  const run = async (p: Promise<unknown>) => {
    setActionError(null);
    try {
      await p;
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Action failed.");
    }
  };

  // Gate keys are the stable identifiers from `live_trading_lock.py`
  // (env / key / unlock_flag / quiz / kill_flag / account). Each row offers
  // the ONE action that satisfies it — the quiz and the kill flag keep their
  // existing dedicated surfaces, so those rows point rather than duplicate.
  const gateAction = (g: ReadinessGate): React.ReactNode => {
    switch (g.key) {
      case "env":
        if (!g.passing) {
          return (
            <button type="button" onClick={() => setConfirmEnable(true)}>
              Enable…
            </button>
          );
        }
        // P.105 review — only offer Turn off when the IN-APP toggle is what
        // satisfied the gate. When an environment/settings value enabled it
        // (a headless deploy, or a stray LIVE_TRADING_ENABLED in a .env),
        // writing the toggle off leaves the gate green: a button that
        // silently fails to close the real-money master switch is worse
        // than no button. The gate's own detail explains what to do instead.
        return g.source === "env" ? null : (
          <button
            type="button"
            onClick={() =>
              void run(setEnabled.mutateAsync({ enabled: false }))
            }
          >
            Turn off
          </button>
        );
      case "key":
        return g.passing ? null : (
          <button type="button" onClick={() => focusSetting("alpaca_live_key")}>
            Add live key
          </button>
        );
      case "unlock_flag":
        return g.passing ? (
          <button type="button" onClick={() => void run(disarm.mutateAsync())}>
            Disarm
          </button>
        ) : (
          <button type="button" onClick={() => void run(arm.mutateAsync())}>
            Arm for today
          </button>
        );
      case "quiz":
        return g.passing ? null : (
          <button type="button" onClick={() => setShowQuiz(true)}>
            Take the quiz
          </button>
        );
      case "kill_flag":
        // P.91 Batch 6 — folded in from the retired LiveLockStatus panel.
        // The flag is written by a daily-loss KILL tier; clearing it is a
        // deliberate act after reviewing WHY it fired (the gate's detail
        // carries the tier + reason), so it is confirm-gated + audited.
        return g.passing ? null : (
          <button type="button" onClick={() => setConfirmClearKill(true)}>
            Clear kill flag
          </button>
        );
      case "account": {
        // P.96 B2 — the gate most often named by the 409 had NO fix action.
        // Its remedy is pressing "Test connection" on the LIVE key (the
        // probe stamp expires after 24h, so a setup done yesterday shows
        // this gate red with no operator mistake).
        if (g.passing) return null;
        // P.107 — "Re-test" asserts there is something to re-test. With no
        // LIVE key ever saved, pressing it scrolled to an empty password
        // field, which reads as a broken button. This gate is ANSWERED BY
        // THE BROKER when the key is verified; until then there is nothing
        // to do here.
        const keyGate = d?.gates.find((x) => x.key === "key");
        if (keyGate && !keyGate.passing) {
          return (
            <span data-testid="account-waits-on-key" style={label}>
              Waiting on the LIVE key check above
            </span>
          );
        }
        return (
          <button type="button" onClick={() => focusSetting("alpaca_live_key")}>
            Re-test the LIVE key
          </button>
        );
      }
      case "engine_kill":
        // P.105 F — the last gate with no fix action. It passes today, so
        // this was an actionless dead end only by construction: if a -5%
        // FLATTEN, a drawdown kill or the KILL button ever engages it, the
        // operator got a red row with nothing to click. Same remedy the
        // status card offers, confirm-gated for the same reason.
        return g.passing ? null : (
          <button type="button" onClick={() => setConfirmStart(true)}>
            Start engine
          </button>
        );
      default:
        return null;
    }
  };

  return (
    <section
      // P.91 Batch 6 — the `fld-` id + tabIndex let the Ctrl-K "Live
      // readiness" command reuse the existing `tra:settings-focus` plumbing
      // to open Settings and scroll/focus this panel.
      id="fld-live-readiness"
      tabIndex={-1}
      style={{
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-md)",
        padding: 12,
        marginTop: 12,
      }}
      aria-label="Go LIVE readiness"
    >
      <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 6 }}>
        <span className="panel-header">🚦 Go LIVE</span>
        {d ? (
          <>
            {/* P.107 — these pills are about LIVE readiness, always. In a
                PAPER session an unscoped green "ORDERS ARMED" is the single
                most misreadable string on this surface for someone about to
                risk real money, and an unscoped red "CANNOT CONNECT" makes
                a perfectly healthy paper session look broken. Say which
                thing the pill is judging. */}
            <Pill variant={d.connect_ready ? "ok" : "warn"}>
              {(d.mode || "").toUpperCase() === "LIVE"
                ? d.connect_ready
                  ? "CAN CONNECT"
                  : "CANNOT CONNECT"
                : d.connect_ready
                  ? "LIVE: READY TO CONNECT"
                  : "LIVE: NOT READY"}
            </Pill>
            <Pill variant={d.orders_ready ? "ok" : "warn"}>
              {(d.mode || "").toUpperCase() === "LIVE"
                ? d.orders_ready
                  ? "ORDERS ARMED"
                  : "ORDERS BLOCKED"
                : d.orders_ready
                  ? "LIVE: ORDERS WOULD BE ALLOWED"
                  : "LIVE: ORDERS BLOCKED"}
            </Pill>
            <Pill variant="neutral">{d.mode}</Pill>
          </>
        ) : null}
      </div>
      {d && (d.mode || "").toUpperCase() !== "LIVE" ? (
        <p data-testid="readiness-mode-scope" style={label}>
          You are in {d.mode} — nothing on this panel is trading real money
          yet. Everything here describes what LIVE would require.
        </p>
      ) : null}

      {/* P.105 E — only a FAILED FIRST LOAD blanks this panel. A later poll
          failing keeps the last payload (and therefore the gate rows and the
          Enable button) on screen with a staleness marker, instead of
          replacing a working checklist with a red sentence. */}
      {q.isError && !d ? (
        <p role="alert" style={{ ...label, color: "var(--neg)" }}>
          Readiness unavailable — the engine could not evaluate it. Nothing is
          armed while this is unknown.
        </p>
      ) : null}
      {q.isError && d ? (
        <p role="status" style={{ ...label, color: "var(--warn)" }}>
          Last poll failed — showing the last known readiness. Retrying.
        </p>
      ) : null}
      {!d && !q.isError ? <p style={label}>Loading readiness…</p> : null}

      {d ? (
        <>
          {/* P.105 C — the state below is not this machine's. Say so first:
              every gate is about to be answered from a different database,
              and virgin gates read exactly like settings that reverted. */}
          {d.state_redirect_note ? (
            <p
              role="alert"
              data-testid="readiness-state-redirect"
              style={{ ...label, color: "var(--neg)", marginTop: 2 }}
            >
              {d.state_redirect_note}
            </p>
          ) : null}

          {/* P.105 D — the one way LIVE can go off with no operator action. */}
          {d.live_toggle_unreadable ? (
            <p
              role="alert"
              data-testid="readiness-toggle-unreadable"
              style={{ ...label, color: "var(--neg)", marginTop: 2 }}
            >
              The saved LIVE toggle could not be read
              {d.live_toggle_unreadable.err
                ? ` (${d.live_toggle_unreadable.err})`
                : ""}
              , so real-money orders are refused until it can be. Your setting
              has not been changed.
            </p>
          ) : null}

          {d.migration_note ? (
            <p style={{ ...label, color: "var(--warn)" }}>{d.migration_note}</p>
          ) : null}

          {/* ── P.106: the setup path ── */}
          {(() => {
            const byKey = (k: string) => d.gates.find((g) => g.key === k);
            const pass = (k: string) => byKey(k)?.passing === true;
            const inLive = (d.mode || "").toUpperCase() === "LIVE";

            // Two of the seven are not TASKS — they are "nothing has gone
            // wrong" states. They belong in the checks list, and as a loud
            // banner if they ever fail, never as a step to tick off.
            const safety = ["kill_flag", "engine_kill"]
              .map(byKey)
              .filter((g): g is ReadinessGate => !!g && !g.passing);

            const steps: SetupStep[] = [
              {
                id: "enable",
                title: "Turn on live trading",
                why: "A master switch stored on this machine. You do it once — it survives restarts and updates.",
                done: pass("env"),
                action: (
                  <button type="button" onClick={() => setConfirmEnable(true)}>
                    Turn on
                  </button>
                ),
              },
              {
                id: "quiz",
                title: "Pass the safety quiz",
                why: "Five questions on what the bot does with real money. Valid for 30 days.",
                done: pass("quiz"),
                action: (
                  <button type="button" onClick={() => setShowQuiz(true)}>
                    Take the quiz
                  </button>
                ),
              },
              {
                id: "key",
                title: "Add your live account key",
                why: "Paste the key from your funded Alpaca live account, then press Test connection. That one press satisfies two of the checks.",
                done: pass("key") && pass("account"),
                detail: byKey("key")?.passing
                  ? byKey("account")?.detail
                  : byKey("key")?.detail,
                action: (
                  <button
                    type="button"
                    onClick={() => focusSetting("alpaca_live_key")}
                  >
                    Add live key
                  </button>
                ),
              },
              {
                id: "alerts",
                title: "Set up alerts on your phone",
                why: "Not one of the seven checks, but no strategy can be switched on in LIVE until an alert channel has been verified — so skipping it stops you at the last step.",
                done: d.alerts.ok === true,
                action: (
                  <button
                    type="button"
                    onClick={() => focusSetting("ntfy_topic")}
                  >
                    Set up alerts
                  </button>
                ),
              },
              {
                id: "mode",
                title: "Switch the bot to LIVE",
                why: "Do this within 24 hours of testing your key — the account check expires and the switch will refuse.",
                done: inLive,
                action: (
                  <span style={{ ...label, fontFamily: "var(--font-sans)" }}>
                    Use the mode menu in the header
                  </span>
                ),
              },
              {
                id: "arm",
                title: "Arm for today",
                why: "The last switch before a real order. It expires overnight, so this one is every trading day.",
                done: pass("unlock_flag"),
                action: (
                  <button
                    type="button"
                    onClick={() => void run(arm.mutateAsync())}
                  >
                    Arm for today
                  </button>
                ),
              },
            ];

            const doneCount = steps.filter((s) => s.done).length;
            const currentIdx = steps.findIndex((s) => !s.done);

            return (
              <div style={{ marginTop: 10 }}>
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "baseline",
                    marginBottom: 4,
                  }}
                >
                  <span className="panel-header">Setup</span>
                  <span style={label} data-testid="setup-progress">
                    {doneCount} of {steps.length} done
                  </span>
                </div>

                {/* Something is actively wrong — not a step, a stop. */}
                {safety.map((g) => (
                  <p
                    key={g.key}
                    role="alert"
                    data-testid={`setup-blocked-${g.key}`}
                    style={{ ...label, color: "var(--neg)" }}
                  >
                    Stopped: {g.label.toLowerCase()} — {g.detail ?? "see the checks below"}.
                  </p>
                ))}

                {steps.map((s, i) => (
                  <StepRow
                    key={s.id}
                    n={i + 1}
                    step={s}
                    state={
                      s.done ? "done" : i === currentIdx ? "current" : "later"
                    }
                  />
                ))}

                {currentIdx === -1 ? (
                  <p
                    data-testid="setup-complete-note"
                    style={{ ...label, fontFamily: "var(--font-sans)", marginTop: 8 }}
                  >
                    Setup is complete — the account is connected and orders are
                    allowed. That is not the same as trading: every strategy
                    starts switched off in LIVE, and none has passed this
                    project&apos;s own promotion gate, so switching one on takes
                    a typed override that is recorded and expires after 7 days.
                  </p>
                ) : null}
              </div>
            );
          })()}

          {/* ── the seven checks, in full — the evidence behind the path ── */}
          <div style={{ marginTop: 12 }}>
            <button
              type="button"
              onClick={() => setShowAllChecks((v) => !v)}
              aria-expanded={showAllChecks}
              style={{
                background: "none",
                border: "none",
                color: "var(--text-secondary)",
                cursor: "pointer",
                padding: 0,
              }}
            >
              {showAllChecks ? "▾" : "▸"} All {d.gates.length} safety checks
            </button>
            {showAllChecks ? (
              <div style={{ marginTop: 6 }}>
                {/* P.96 B2 — the executor's own blocker list. P.106 moved it
                    in here: above the setup path it just repeated, in gate
                    jargon, what the numbered steps already say. It still
                    matters when a check fails for a reason the path cannot
                    express, so it stays exactly one click away. */}
                {!d.orders_ready && d.blockers.length ? (
                  <p
                    data-testid="readiness-blockers"
                    style={{ ...label, color: "var(--neg)", marginBottom: 4 }}
                  >
                    Blocking: {d.blockers.join(" · ")}
                  </p>
                ) : null}
                {d.gates.length === 0 ? (
                  <p style={label}>
                    No check detail available
                    {d.gates_error ? ` (${d.gates_error})` : ""}.
                  </p>
                ) : (
                  d.gates.map((g) => (
                    <GateRow
                      key={g.key}
                      gate={g}
                      action={gateAction(g)}
                      hintOverride={
                        g.key === "account" &&
                        !g.passing &&
                        d.gates.find((x) => x.key === "key")?.passing === false
                          ? "This one is answered by your broker when the LIVE key above is verified — there is nothing to do here yet."
                          : null
                      }
                    />
                  ))
                )}
              </div>
            ) : null}
          </div>

          {actionError ? (
            <p role="alert" style={{ ...label, color: "var(--neg)", marginTop: 6 }}>
              {actionError}
            </p>
          ) : null}

          {/* ── P.106: the reference blocks, folded away.
              Broker account, dollar limits, the day-trade rule and the
              alert channel are all real and all honest, but as four
              always-open blocks of jargon under the checklist they buried
              the one thing the operator came here to do. The setup path
              says the actionable part of each in plain words; this keeps
              the evidence one click away rather than deleting it. ── */}
          <div style={{ marginTop: 12 }}>
            <button
              type="button"
              onClick={() => setShowDetails((v) => !v)}
              aria-expanded={showDetails}
              style={{
                background: "none",
                border: "none",
                color: "var(--text-secondary)",
                cursor: "pointer",
                padding: 0,
              }}
            >
              {showDetails ? "▾" : "▸"} Account, limits and day-trade rules
            </button>
          </div>

          {showDetails ? (
          <>
          {/* ── account ── */}
          <div style={{ marginTop: 12 }}>
            <div className="panel-header">Broker account</div>
            {d.account.profile ? (
              <div style={label}>
                ••••{d.account.profile.account_last4 ?? "????"} ·{" "}
                {d.account.profile.status ?? "status unknown"} ·{" "}
                {d.account.profile.account_type ?? "type unknown"} ·{" "}
                {d.account.profile.equity == null
                  ? "equity unknown"
                  : fmtAmount(d.account.profile.equity)}
                {d.account.profile.shorting_enabled === false
                  ? " · shorting off"
                  : ""}
                <br />
                {d.account.source === "live" ? (
                  "read just now"
                ) : (
                  <AccountStampAge
                    asOf={d.account.as_of}
                    ageS={d.account.age_s}
                    maxAgeS={d.account.max_age_s}
                    onRenew={() => focusSetting("alpaca_live_key")}
                  />
                )}
              </div>
            ) : (
              <Unknown
                why={
                  d.account.error
                    ? `broker read failed (${d.account.error})`
                    : "no live key verified yet"
                }
              />
            )}
          </div>

          {/* ── limits in dollars ── */}
          <div style={{ marginTop: 12 }}>
            <div className="panel-header">Limits at current equity</div>
            {d.limits.dollars ? (
              <div style={label}>
                Max position {fmtAmount(d.limits.dollars.max_position_value)} ·
                max daily risk {fmtAmount(d.limits.dollars.max_daily_dollar_risk)}{" "}
                (on {fmtAmount(d.limits.dollars.equity)})
              </div>
            ) : (
              <Unknown
                why={d.limits.error ?? "account equity not readable yet"}
              />
            )}
          </div>

          {/* ── PDT ── */}
          <div style={{ marginTop: 12 }}>
            <div className="panel-header">Pattern-day-trader headroom</div>
            {d.pdt.applies ? (
              <div style={label}>
                {d.pdt.headroom == null ? (
                  <Unknown
                    why={
                      d.pdt.block_reason ??
                      (d.pdt.source && d.pdt.source !== "executor"
                        ? `day-trade count unavailable (${d.pdt.source})`
                        : "day-trade count unavailable")
                    }
                  />
                ) : (
                  <>
                    {d.pdt.headroom} of {d.pdt.max_day_trades} day trades left
                    over {d.pdt.window}
                    {d.pdt.count == null
                      ? ""
                      : ` (used ${d.pdt.count}, per ${d.pdt.count_source})`}
                    {/* P.107 — the panel used to ignore `pending` entirely,
                        so with two open same-day LIVE rows it said "2 left"
                        while the executor refused every intraday entry. */}
                    {d.pdt.pending ? ` · ${d.pdt.pending} already committed today` : ""}
                    {d.pdt.pattern_day_trader
                      ? " — broker has flagged this account, so a closing leg would be refused"
                      : ""}
                    {d.pdt.block_reason ? (
                      <div style={{ color: "var(--neg)" }}>
                        Intraday entries are being refused: {d.pdt.block_reason}
                      </div>
                    ) : null}
                  </>
                )}
              </div>
            ) : d.pdt.equity == null ? (
              /* P.107 — this used to read the flat sentence "Does not bind
                 right now." whenever equity was NULL, because `applies` is
                 `rule_active AND equity < 25k` and a null equity makes that
                 false. So with no LIVE key verified the panel asserted a
                 real trading restriction does not apply — a negative the
                 app cannot prove, about the exact rule a sub-$25k account
                 hits first. Every other unknown here degrades to Unknown;
                 this one degraded to a false green. */
              <Unknown
                why="no account equity read yet — the day-trade limit cannot be judged until a LIVE account is verified"
              />
            ) : (
              <div style={label}>
                Does not bind right now
                {!d.pdt.under_25k
                  ? " (equity is above $25k)"
                  : !d.pdt.rule_active
                    ? " (rule switched off in limits)"
                    : ""}
                .
              </div>
            )}
          </div>

          {/* ── alerts ── */}
          <div style={{ marginTop: 12 }}>
            <div className="panel-header">Alert channel</div>
            <div style={label}>
              {d.alerts.ok ? (
                <>
                  Verified{d.alerts.channel ? ` (${d.alerts.channel})` : ""}
                  {d.alerts.age_days != null
                    ? ` ${d.alerts.age_days.toFixed(1)} days ago`
                    : ""}
                  .
                </>
              ) : (
                <>
                  Not verified — {d.alerts.reason ?? "no channel confirmed"}. A
                  strategy cannot be enabled in LIVE until an alert channel has
                  been verified.
                </>
              )}
            </div>
          </div>
          </>
          ) : null}

          {/* ── strategies ── */}
          <div style={{ marginTop: 12 }}>
            <button
              type="button"
              onClick={() => setShowStrategies((v) => !v)}
              aria-expanded={showStrategies}
              style={{
                background: "none",
                border: "none",
                color: "var(--text-secondary)",
                cursor: "pointer",
                padding: 0,
              }}
            >
              {/* P.106 — `enabled_live_count` counts what is enabled in the
                  CURRENT mode. Labelling it "enabled in LIVE" while running
                  DEMO read as "10 strategies are ready to trade real money",
                  which is the opposite of true: every strategy registers OFF
                  in LIVE. Name the mode we are actually reporting. */}
              {showStrategies ? "▾" : "▸"} Strategies ({d.strategies.length}) ·{" "}
              {d.enabled_live_count} on in {d.mode}
            </button>
            {(d.mode || "").toUpperCase() !== "LIVE" ? (
              <div style={label}>
                Every strategy starts switched OFF in LIVE — this count is for{" "}
                {d.mode}.
              </div>
            ) : null}
            {/* P.107 — the honesty note lived INSIDE the collapsed body, so
                the one sentence that says what these verdicts do and do not
                mean was off-screen by default while the numbers it
                qualifies are what an operator screenshots and acts on. It
                renders in both states now. */}
            <p
              data-testid="readiness-honesty-note"
              style={{
                ...label,
                fontFamily: "var(--font-sans)",
                fontStyle: "italic",
                marginTop: 4,
              }}
            >
              {d.honesty_note}
            </p>
            {/* P.107 — and the dead end. "0 enabled in LIVE" with eleven
                refusals and no control anywhere read as "connecting = it
                trades", then "the app is broken". Arming happens in
                Strategy Lab; nothing on this surface said so. */}
            <div style={{ ...label, marginTop: 4 }}>
              Nothing trades in LIVE until you switch a strategy on
              individually in Strategy Lab. Rows reading NOT YET can still be
              armed there with a typed override, which is recorded as a
              CRITICAL audit event and expires after 7 days.{" "}
              <button
                type="button"
                data-testid="open-strategy-lab"
                onClick={() =>
                  window.dispatchEvent(
                    new CustomEvent("tra:open-drawer", { detail: "lab" }),
                  )
                }
                style={{
                  background: "none",
                  border: "none",
                  padding: 0,
                  color: "var(--cyan)",
                  cursor: "pointer",
                  textDecoration: "underline",
                  fontSize: "var(--fs-xs)",
                }}
              >
                Open Strategy Lab →
              </button>
            </div>
            {showStrategies ? (
              <div style={{ marginTop: 6 }}>
                {d.strategies.length === 0 ? (
                  <p style={label}>No scored strategies registered.</p>
                ) : (
                  d.strategies.map((r) => (
                    <StrategyRow key={r.strategy_id} row={r} />
                  ))
                )}
              </div>
            ) : null}
          </div>
        </>
      ) : null}

      <ConfirmModal
        open={confirmClearKill}
        title="Clear the kill flag?"
        destructive
        confirmLabel="Clear flag"
        body={
          <>
            A daily-loss KILL tier wrote this flag to stop real-money trading
            after a bad day. Clearing it makes the <code>kill_flag</code> gate
            pass immediately — do it only after you have reviewed what caused
            the loss. The action is audited.
          </>
        }
        onConfirm={() => {
          setConfirmClearKill(false);
          void run(clearKill.mutateAsync());
        }}
        onCancel={() => setConfirmClearKill(false)}
      />

      <ConfirmModal
        open={confirmStart}
        title="Start the engine?"
        destructive
        confirmLabel="Start engine"
        body={
          <>
            The kill switch is engaged — a daily-loss FLATTEN, a drawdown
            kill, or the KILL button stopped trading. Starting clears it and
            makes the <code>engine_kill</code> gate pass, so do it only after
            you have reviewed what caused the kill. The action is audited.
          </>
        }
        onConfirm={() => {
          setConfirmStart(false);
          void run(startEngine.mutateAsync());
        }}
        onCancel={() => setConfirmStart(false)}
      />

      <ConfirmModal
        open={confirmEnable}
        title="Enable real-money trading"
        destructive
        requireTypedText={ENABLE_LIVE_PHRASE}
        confirmLabel="Enable LIVE trading"
        body={
          <>
            This turns on the master switch for real-money orders. It does not
            by itself place a trade — every order still needs the other gates,
            and every strategy still starts OFF in LIVE until you enable it
            individually.
          </>
        }
        onConfirm={() => {
          setConfirmEnable(false);
          void run(
            setEnabled.mutateAsync({
              enabled: true,
              typed: ENABLE_LIVE_PHRASE,
            }),
          );
        }}
        onCancel={() => setConfirmEnable(false)}
      />

      {showQuiz ? <QuizModal onClose={() => setShowQuiz(false)} /> : null}
    </section>
  );
}
