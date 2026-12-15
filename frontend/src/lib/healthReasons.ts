/**
 * healthReasons (P.106) — turn `/api/health/summary` into plain-English
 * sentences the operator can act on.
 *
 * Before this, the hero card said:
 *
 *   "Bot needs attention: running with a warning — check the SYSTEM badge"
 *
 * which sent the operator hunting for a reason the BACKEND HAD ALREADY
 * WRITTEN DOWN. Every amber/red condition either carries its own
 * operator-readable text — `kill_reason_decoded`, `idle_detail`,
 * `broker_note`, `wiring.detail[].reason`, `state_redirect` — or is a
 * machine code in `reasons[]` that this module translates.
 *
 * Nothing here invents a diagnosis: when the backend supplies prose we show
 * the backend's prose verbatim, and a code we do not recognise is rendered
 * as itself rather than guessed at.
 */
import type { HealthSummary } from "./hooks/useHealthSummary";

/** Where the operator goes to fix it. Consumed by the hero card's button. */
export interface HealthFix {
  /** Drawer id understood by the `tra:open-drawer` listener in AppFrame. */
  drawer: string;
  /** Optional `fld-<field>` anchor for the `tra:settings-focus` follow-up. */
  field?: string;
  label: string;
}

export interface HealthExplanation {
  key: string;
  /** One line for the hero card. Never longer than ~120 chars. */
  short: string;
  /** The full backend-authored text, shown as the hover title. */
  text: string;
  fix?: HealthFix;
}

/**
 * Short headlines for wiring gaps whose backend `reason` is a paragraph.
 * These say the SAME thing in one line — they never soften or re-diagnose.
 */
const WIRING_SHORT: Record<string, string> = {
  alert_channel_verified:
    "No alert channel is verified — the bot cannot reach you if something breaks.",
};

/** First sentence, capped — used when we have no hand-written short form. */
function firstSentence(text: string, cap = 120): string {
  const trimmed = text.trim();
  const dot = trimmed.indexOf(". ");
  const head = dot > 0 ? trimmed.slice(0, dot + 1) : trimmed;
  return head.length > cap ? `${head.slice(0, cap - 1).trimEnd()}…` : head;
}

const ALERTS_FIX: HealthFix = {
  drawer: "settings",
  field: "ntfy_topic",
  label: "Set up alerts",
};
const AUDIT_FIX: HealthFix = { drawer: "audit", label: "Open the log" };

function plural(n: number, one: string, many: string): string {
  return n === 1 ? one : many;
}

/**
 * Codes with no backend-authored prose. Each returns a sentence that says
 * what is wrong AND what it means — never a bare restatement of the code.
 */
function codeToText(
  code: string,
): Omit<HealthExplanation, "short"> | null {
  const num = (prefix: string): number | null => {
    if (!code.startsWith(prefix)) return null;
    const n = Number(code.slice(prefix.length).replace(/s$/, ""));
    return Number.isFinite(n) ? n : null;
  };

  if (code === "internet_offline") {
    return {
      key: code,
      text: "No internet connection — the bot cannot reach the market or your broker.",
    };
  }
  if (code === "engine_not_running") {
    return {
      key: code,
      text: "The trading engine is not running, so nothing is being watched or traded.",
    };
  }
  if (code === "engine_paused") {
    return {
      key: code,
      text: "The bot is paused — it manages open positions but will not open new ones.",
    };
  }
  if (code === "data_source_simulated") {
    return {
      key: code,
      text: "Prices are simulated, not real market data. Results are not meaningful.",
    };
  }
  if (code === "feed_degraded") {
    return {
      key: code,
      text: "The market-data feed is degraded — prices may be stale.",
    };
  }
  if (code === "websocket_bars_stopped") {
    return {
      key: code,
      text: "The live price stream stopped; prices are coming from slower backup polling.",
    };
  }
  if (code === "rest_rescue_failing") {
    return {
      key: code,
      text: "Backup price polling is failing, so some symbols have no fresh prices.",
    };
  }
  if (code === "safety_loops_unverified") {
    return {
      key: code,
      text: "The safety loops have not reported in yet — their health is unknown.",
    };
  }
  if (code === "all_strategies_locked") {
    return {
      key: code,
      text: "Every strategy is locked, so none of them is placing capital right now.",
    };
  }
  if (code === "live_toggle_unreadable") {
    return {
      key: code,
      text: "The LIVE trading setting could not be read, so it is being treated as OFF.",
    };
  }

  let n = num("clock_skew_");
  if (n !== null) {
    const mins = Math.round(Math.abs(n) / 60);
    return {
      key: "clock_skew",
      text: `Your PC clock is off by about ${mins} ${plural(mins, "minute", "minutes")} — market timing will be wrong until you sync it.`,
    };
  }
  n = num("critical_events_1h_");
  if (n !== null) {
    return {
      key: "critical_events",
      text: `${n} critical ${plural(n, "event", "events")} in the last hour.`,
      fix: AUDIT_FIX,
    };
  }
  n = num("errors_1h_");
  if (n !== null) {
    return {
      key: "errors_1h",
      text: `${n} ${plural(n, "error", "errors")} in the last hour.`,
      fix: AUDIT_FIX,
    };
  }
  n = num("safety_loops_dead_");
  if (n !== null) {
    return {
      key: "safety_loops_dead",
      text: `${n} safety ${plural(n, "loop has", "loops have")} stopped running.`,
    };
  }
  n = num("safety_loops_erroring_");
  if (n !== null) {
    return {
      key: "safety_loops_erroring",
      text: `${n} safety ${plural(n, "loop is", "loops are")} erroring.`,
    };
  }
  n = num("rest_rescue_core_symbols_");
  if (n !== null) {
    return {
      key: "rest_rescue_core",
      text: `${n} core ${plural(n, "symbol is", "symbols are")} on backup polling instead of the live stream.`,
    };
  }
  n = num("db_size_mb_");
  if (n !== null) {
    return {
      key: "db_size",
      text: `The database has grown to ${n} MB.`,
    };
  }
  n = num("conviction_eval_stale_");
  if (n !== null) {
    const hrs = Math.round(n / 3600);
    return {
      key: "conviction_stale",
      text: `The strategy evaluator has not run in about ${hrs} ${plural(hrs, "hour", "hours")}.`,
    };
  }
  if (code.startsWith("breaker_")) {
    const tier = code.slice("breaker_".length);
    return {
      key: "breaker",
      text: `The daily-loss breaker is at ${tier} — trading is restricted until it clears.`,
    };
  }

  // Codes whose detail is rendered separately (wiring rows, the redirect
  // note) — swallow the bare count so it is not shown twice.
  if (code.startsWith("wiring_gaps")) return null;
  if (code.startsWith("cross_mode_open_positions")) return null;
  if (code === "state_redirected") return null;
  // kill_switch_engaged is always accompanied by kill_reason_decoded.
  if (code === "kill_switch_engaged") return null;

  return null;
}

/**
 * Ordered, de-duplicated explanations — most urgent first. Empty when the
 * bot is healthy.
 */
export function explainHealth(
  h: HealthSummary | undefined | null,
): HealthExplanation[] {
  if (!h) return [];
  const out: HealthExplanation[] = [];
  const seen = new Set<string>();
  // `short` defaults to the first sentence of the backend text, so a source
  // we have not hand-shortened still fits on one line.
  const push = (
    e: (Omit<HealthExplanation, "short"> & { short?: string }) | null,
  ) => {
    if (!e || !e.text || seen.has(e.key)) return;
    seen.add(e.key);
    out.push({ ...e, short: e.short ?? firstSentence(e.text) });
  };

  // 1. Backend-authored prose, most urgent first.
  if (h.kill_reason_decoded) {
    push({ key: "kill", text: h.kill_reason_decoded });
  }
  if (h.idle_detail) push({ key: "idle", text: h.idle_detail });
  const brokerNote = (h as { broker_note?: string | null }).broker_note;
  if (brokerNote) push({ key: "broker", text: brokerNote });

  // 2. Wiring gaps carry their own operator-readable `reason` string — the
  //    alert-channel gap is the one nearly every operator hits.
  for (const d of h.wiring?.detail ?? []) {
    if (d.severity !== "amber" && d.severity !== "red") continue;
    const short = WIRING_SHORT[d.key];
    push({
      key: `wiring:${d.key}`,
      text: d.reason || d.label,
      ...(short ? { short } : {}),
      ...(d.key === "alert_channel_verified" ? { fix: ALERTS_FIX } : {}),
    });
  }

  // 3. P.107 — positions left open under a mode we are no longer running.
  //    Named, because the app manages nothing about them any more.
  const orphans = (
    h as { cross_mode_open_positions?: Array<{ symbol: string; source: string }> | null }
  ).cross_mode_open_positions;
  if (orphans && orphans.length) {
    const syms = [...new Set(orphans.map((o) => o.symbol).filter(Boolean))];
    const where = [...new Set(orphans.map((o) => o.source).filter(Boolean))];
    const n = orphans.length;
    push({
      key: "cross_mode_orphans",
      short: `${n} position${n === 1 ? "" : "s"} left open in ${where.join("/")}${
        syms.length ? ` (${syms.join(", ")})` : ""
      } — this app no longer manages ${n === 1 ? "it" : "them"}.`,
      text:
        `${n} position${n === 1 ? " is" : "s are"} still open under ${where.join("/")}, ` +
        `but the app is running a different mode. The max-hold sweep, the ` +
        `end-of-day flatten and the kill switch are all scoped to the mode ` +
        `in use, so nothing here will close ${n === 1 ? "it" : "them"}. Only ` +
        `the stop and target orders already at your broker remain, and an ` +
        `intraday bracket's legs expire at the close. Close ${
          n === 1 ? "it" : "them"
        } at your broker, or switch back to ${where.join("/")}.`,
    });
  }

  // 4. The redirected-state note (P.105) is already a full sentence.
  const redirect = (h as { state_redirect?: string | null }).state_redirect;
  if (redirect) push({ key: "state_redirect", text: redirect });

  // 5. Everything else, translated from its code.
  for (const code of h.reasons ?? []) push(codeToText(code));

  return out;
}
