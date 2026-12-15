/**
 * Critical toasts from live WebSocket frames (mounted once, app-wide, by
 * useCriticalToastWiring in AppFrame).
 *
 * The P.37 toast bridge listened for `action` names no backend publisher
 * sends, so these toasts never appeared. This maps the HEALTH frames the
 * backend DOES publish:
 *
 *  - `{event: "KILL_SWITCH_ENGAGING", reason}` the moment a kill engages.
 *  - `{event: "KILL_SWITCH", reason, orders_canceled, positions_closed,
 *    own_rows, unverified, complete}` once its flatten pass finishes.
 *    `positions_closed` counts close orders SENT, so only `complete: true`
 *    is read as a confirmed flatten. Both kill frames share one toast key,
 *    so an incident is one toast: the outcome replaces "engaging".
 *    A kill you pressed yourself (`operator_kill_via_ui`) reports in the UI
 *    that sent it, so it isn't toasted twice.
 *    A flatten that raised or was cancelled sends `interrupted: true`; an
 *    operator re-press reports under the kill's original reason, so its
 *    outcome replaces that kill's toast.
 *  - `{event: "DAILY_LOSS_BREAKER", tier, loss_pct, actions}`, published only
 *    when the tier escalates. `loss_pct` is a signed fraction (-0.05 = -5%).
 *    WARN is its own amber toast that clears. PAUSE, FLATTEN, KILL_24H and
 *    KILL_7D share one red toast that stays: a kill tier may find the kill
 *    already engaged (no new kill toast), and in DEMO it pauses entries
 *    without engaging the kill.
 *
 * Mode switches you make show their own result, and automatic strategy
 * stand-downs appear in LIVE DECISIONS; neither is published on these topics.
 */
export interface CriticalToast {
  tone: "error" | "warn";
  message: string;
  persist: boolean;
  /** Replaces a showing toast with the same key instead of adding another. */
  key?: string;
}

const OPERATOR_KILL_REASON = "operator_kill_via_ui";
const KILL_TIERS = new Set(["FLATTEN", "KILL_24H", "KILL_7D"]);
/** One toast per breaker episode: each escalation replaces the last. */
const BREAKER_KEY = "breaker";

function num(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

export function criticalToastForFrame(topic: string, payload: unknown): CriticalToast | null {
  if (topic !== "HEALTH" || payload === null || typeof payload !== "object") return null;
  const p = payload as Record<string, unknown>;
  const reason = typeof p.reason === "string" ? p.reason : "";
  const because = reason ? ` (${reason})` : "";

  if (p.event === "KILL_SWITCH_ENGAGING" || p.event === "KILL_SWITCH") {
    if (reason === OPERATOR_KILL_REASON) return null;
    const key = `kill:${reason}`;
    if (p.event === "KILL_SWITCH_ENGAGING") {
      return {
        tone: "error",
        message: `Kill switch engaged${because}: new entries are blocked and this system's positions are being closed.`,
        persist: true,
        key,
      };
    }
    const sent = num(p.positions_closed);
    const canceled = num(p.orders_canceled);
    const counts =
      sent !== null && canceled !== null
        ? `${sent} close order(s) sent, ${canceled} order(s) cancelled`
        : "";
    if (p.complete === true) {
      return {
        tone: "warn",
        message: `Kill switch flatten finished${because}${counts ? `: ${counts}` : ""}. No position is left unconfirmed; entries stay blocked until the kill is lifted.`,
        persist: false,
        key,
      };
    }
    const unverified = num(p.unverified);
    const detail =
      p.interrupted === true
        ? "the flatten was interrupted before it finished"
        : unverified !== null && unverified > 0
        ? `${unverified} position(s) not confirmed closed`
        : p.complete === false
          ? "the flatten could not be confirmed"
          : "the flatten result isn't known";
    return {
      tone: "error",
      message: `Kill switch flatten NOT confirmed${because}: ${detail}${counts ? ` (${counts})` : ""}. Check open positions.`,
      persist: true,
      key,
    };
  }

  if (p.event === "DAILY_LOSS_BREAKER") {
    const tier = typeof p.tier === "string" ? p.tier : "";
    if (!tier || tier === "OK") return null;
    const loss = num(p.loss_pct);
    const pct = loss !== null ? ` at ${(loss * 100).toFixed(2)}% today` : "";
    const actions = Array.isArray(p.actions) ? p.actions.map(String) : [];
    if (tier === "WARN") {
      // Unkeyed: a WARN (e.g. the next day's) never replaces a red breaker toast.
      return { tone: "warn", message: `Daily-loss breaker WARN${pct}.`, persist: false };
    }
    if (KILL_TIERS.has(tier)) {
      const demoSkip = actions.includes("kill_skipped_demo");
      return {
        tone: "error",
        message: demoSkip
          ? `Daily-loss breaker ${tier}${pct}: new entries are paused. DEMO: the kill switch was not engaged. See the breaker banner.`
          : `Daily-loss breaker ${tier}${pct}: the kill switch was called to close this system's positions and new entries are blocked. Check open positions and the breaker banner.`,
        persist: true,
        key: BREAKER_KEY,
      };
    }
    return {
      tone: "error",
      message: `Daily-loss breaker ${tier}${pct}: new entries are paused. See the breaker banner.`,
      persist: true,
      key: BREAKER_KEY,
    };
  }

  return null;
}
