/**
 * P.103 (G4) — what the kill switch touches, said once for the confirm dialog
 * (AppFrame) and the Help drawer. Both read "Cancels ALL open orders and
 * CLOSES every position", but since P.90/P.91 the kill acts on this app's own
 * book in the current mode: it cancels the orders this app placed (and their
 * legs) and closes the shares this app holds (a close is sized to this app's
 * own quantity). P.103 round 22 — not "manual orders are left alone": when a
 * close is refused, or one of this app's stop or target orders cannot be
 * cancelled, the kill cancels every other open order on that symbol, a manual
 * one included, so the position can close (kill_switch._free_symbol_orders).
 */
export const KILL_SCOPE =
  "Cancels the open orders this app placed and CLOSES the positions this app " +
  "holds in the current mode (each close is sized to this app's own shares). " +
  "If a close is refused, or one of this app's stop or target orders can't be " +
  "cancelled, it also cancels every other open order on that symbol, a manual " +
  "one included, so the position can close.";

export const KILL_CONFIRM_BODY =
  `${KILL_SCOPE} This cannot be undone for any partial fills already executed.`;

export const KILL_HELP_BODY =
  `${KILL_SCOPE} Hotkey Ctrl+Shift+K. Used as the nuclear option — partial ` +
  "fills can't be undone.";
