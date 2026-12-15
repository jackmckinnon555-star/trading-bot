/**
 * P.100 verification V19 — surface what `/api/control/kill` actually did.
 *
 * The endpoint reports `complete: false` (with a plain-English `note`) when
 * the broker did not confirm every position closed, and `in_progress: true`
 * when a flatten was already running. Every UI caller used to discard the
 * response, so a kill that left a position unconfirmed looked exactly like a
 * clean one.
 */
import { api } from "./api";
import { toast } from "./toast";

export interface KillResponse {
  killed?: boolean;
  complete?: boolean;
  in_progress?: boolean;
  retry?: boolean;
  note?: string | null;
}

/** Repeated presses replace one toast instead of piling up. */
const KILL_PRESS_KEY = "kill-press";

/**
 * P.101 review 6 — what the kill-press toast now showing says. Only a
 * flatten VERDICT ("not confirmed") may keep a later "still running"
 * warning off the screen. A "the kill request failed" error can be
 * wrong (a proxy timed out while the flatten kept running), and hiding
 * the in_progress answer under it left the operator believing the kill
 * never engaged.
 */
let pressToastKind: "verdict" | "request_failed" | "info" | null = null;

const INCOMPLETE_FALLBACK =
  "The kill switch is engaged, but the broker did not confirm every position closed. " +
  "Check OPEN POSITIONS and your broker, then press RETRY FLATTEN.";

export function reportKillResult(resp: KillResponse | null | undefined): void {
  if (!resp) return;
  if (resp.in_progress) {
    // P.101 review 5 — never over an unconfirmed-flatten error that still
    // applies, and never persistent: the running flatten may be an automated
    // one whose result is reported under its own toast, so a sticky "its
    // result will follow" outlived it.
    const showing = toast._peek().find((t) => t.key === KILL_PRESS_KEY);
    if (showing?.tone === "error" && pressToastKind === "verdict") return;
    toast.warn(resp.note || "A flatten is already running — its result will follow.", {
      key: KILL_PRESS_KEY,
    });
    pressToastKind = "info";
    return;
  }
  if (resp.complete === false) {
    toast.error(resp.note || INCOMPLETE_FALLBACK, { persist: true, key: KILL_PRESS_KEY });
    pressToastKind = "verdict";
    return;
  }
  if (resp.complete === true) {
    // P.101 review 5 — a clean result replaces an earlier press's red
    // "not confirmed" toast. The frame for a kill pressed here is not
    // toasted, so nothing else would ever say the retry confirmed it.
    toast.success(
      "Flatten confirmed: no position is left unconfirmed. The kill stays engaged until you press START.",
      { key: KILL_PRESS_KEY },
    );
    pressToastKind = "info";
  }
}

export async function postKill(): Promise<KillResponse | null> {
  try {
    const resp = await api.post<KillResponse>("/api/control/kill");
    reportKillResult(resp);
    return resp;
  } catch (e: unknown) {
    toast.error(
      `The kill request failed: ${e instanceof Error ? e.message : String(e)}. ` +
        "Press KILL again, or use your broker directly.",
      { persist: true, key: KILL_PRESS_KEY },
    );
    pressToastKind = "request_failed";
    return null;
  }
}
