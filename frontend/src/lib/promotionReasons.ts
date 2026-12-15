/**
 * Plain-English copy for the promotion gate's reason codes.
 *
 * P.107 — this table lived inside `EnableStrategyConfirm.tsx`, so the Go
 * LIVE panel printed the RAW codes instead ("Not yet:
 * insufficient_paper_days; realized_sharpe_below_ratio"). Two surfaces
 * describing the same verdicts, one of them in identifiers, is exactly how
 * they drift apart — and the raw form is unreadable to the operator who has
 * to act on it. One table, imported by both.
 *
 * The keys are the backend's own reason strings (`promotion_gate.py`,
 * `live_enable.py`). `reasonText` strips a trailing detail before the
 * lookup, because the gate formats details after ": " and the structural /
 * alert reasons use "(...)" — splitting on "(" alone is the bug (P.100 P0.6)
 * that made every DETAILED failure render as a tick.
 */
export const REASON_COPY: Record<string, string> = {
  insufficient_paper_days: "fewer than 30 days of PAPER history",
  insufficient_paper_trades: "fewer than 30 closed PAPER trades",
  no_paper_start_date: "no PAPER trades recorded for this strategy",
  no_backtest_sharpe_recorded: "no genuine backtest Sharpe on file",
  // P.100 P0.6 — these four keys had DRIFTED from the backend's actual
  // reason strings, so they never matched and rendered as passes.
  backtest_sharpe_below_floor: "backtest Sharpe (net of costs) below 0.5",
  realized_sharpe_below_ratio: "realized Sharpe below 0.5× the backtest",
  no_realized_sharpe_yet:
    "not enough closed trades to compute a realized Sharpe",
  realized_slippage_above_ratio:
    "realized slippage above 1.25× the backtest estimate",
  breaker_fires_in_window: "a risk breaker fired in the last 30 days",
  // ...and these three had no copy at all.
  realized_sharpe_not_annualizable_yet:
    "too few trading days to annualize the realized Sharpe honestly",
  breaker_history_unavailable:
    "the breaker history could not be read — an unreadable history is not evidence of a clean one",
  paper_record_stale: "the PAPER record is older than 45 days",
  requires_options_routing:
    "needs OPTIONS routing — none exists in this app (its orders would reach the equity path as a naked short)",
  requires_shorting_live_long_only: "needs SHORTING — LIVE is long-only",
  // P.103 round 22 — e-mail is tested with "Send test email" on the
  // Reports card; Settings has no e-mail test.
  alert_channel_unverified:
    "no alert channel has been verified (Settings → test the ntfy or Slack alert, " +
    'or "Send test email" on the Reports card)',
  alert_channel_verification_stale:
    "the alert-channel test is older than 7 days — re-run it",
  alert_channel_not_configured:
    "the verified alert channel is no longer configured",
  not_live_mode: "not in LIVE mode",
  unknown_strategy: "strategy is not registered",
};

export function reasonText(r: string): string {
  const key = (r.split(":")[0] ?? r).split("(")[0]?.trim() ?? r;
  return REASON_COPY[key] ?? r;
}
