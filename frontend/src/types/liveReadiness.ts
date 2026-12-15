/**
 * P.91 Batch 6 — GET /api/live-readiness.
 *
 * Mirrors `app/modules/executor/live_readiness.py`. Nullable fields are
 * nullable on purpose: the backend reports what it could not read as `null`
 * with a reason rather than a placeholder number, and the UI must render that
 * distinction rather than paper over it.
 */

export interface ReadinessGate {
  key: string;
  label: string;
  passing: boolean;
  hint?: string | null;
  /**
   * P.91 Batch 7 review — the evaluator's own detail for this gate. The
   * kill-flag gate puts the flag's `tier=` / `reason=` lines here (Batch 6
   * moved that surface off the deleted LiveLockStatus panel), so dropping
   * it from the type meant the panel showed "active until <iso>" with no
   * WHY — the exact thing Batch 6 set out to fix.
   */
  detail?: string | null;
  /** False for the daily arm gate: needed for every ORDER, not to connect. */
  required_for_connect: boolean;
  /**
   * P.105 D — this gate failed because its evidence could not be READ, not
   * because the operator has not done the thing. Both fail closed; a red
   * "TODO" pill on both makes an unreadable LIVE toggle look identical to
   * one that was never enabled, which reads as "my setting reverted".
   */
  unreadable?: boolean;
  /**
   * P.105 review — which source satisfied this gate. For the LIVE-enable
   * gate: "toggle" (the in-app switch, which "Turn off" can actually turn
   * off) or "env" (an environment/settings value set outside the app,
   * which it cannot). Offering Turn off for the second is a button that
   * silently does nothing to the real-money master switch.
   */
  source?: string | null;
}

export interface AccountProfile {
  account_last4: string | null;
  status: string | null;
  equity: number | null;
  pattern_day_trader: boolean;
  daytrade_count: number | null;
  multiplier: number | null;
  account_type: "margin" | "cash" | null;
  shorting_enabled: boolean | null;
  options_approved_level: number | null;
  options_trading_level: number | null;
  trading_blocked?: boolean;
  account_blocked?: boolean;
}

export interface AccountBlock {
  profile: AccountProfile | null;
  /** "live" = read just now; "verified_snapshot" = from the credential test. */
  source: "live" | "verified_snapshot" | "none";
  as_of: string | null;
  error: string | null;
  /**
   * P.107 — how old the verified snapshot is, and how old it is allowed to
   * get (`LIVE_PROFILE_MAX_AGE_S`, 24h). The stamp expiring is the ONE way
   * this gate goes red with no operator mistake — set up in the evening,
   * refused the next morning — and nothing counted down to it. Optional so
   * the panel degrades to "verified N hours ago" against an older backend
   * rather than hardcoding a constant that could drift.
   */
  age_s?: number | null;
  max_age_s?: number | null;
}

export interface LimitsBlock {
  config: Record<string, unknown> | null;
  dollars: {
    equity: number;
    max_position_value: number;
    max_daily_dollar_risk: number;
  } | null;
  equity: number | null;
  error: string | null;
}

export interface AlertsBlock {
  ok: boolean;
  channel?: string | null;
  verified_at?: string | null;
  age_days?: number | null;
  /**
   * P.107 — `alert_channel_status` (live_enable.py) emits THREE keys.
   * Typing only two silently drops ntfy — the free, no-account channel
   * this app itself recommends first, and the fastest route through the
   * alert gate that blocks arming in LIVE.
   */
  configured?: { slack: boolean; email: boolean; ntfy: boolean };
  reason?: string | null;
  max_age_days?: number;
}

export interface PdtBlock {
  applies: boolean;
  rule_active: boolean;
  equity: number | null;
  under_25k: boolean;
  account_type: string | null;
  pattern_day_trader: boolean;
  count: number | null;
  count_source: string;
  headroom: number | null;
  max_day_trades: number;
  window: string;
  /**
   * P.107 — open LIVE rows entered today that will close before the bell.
   * The gate subtracts these; this block used to ignore them entirely, so
   * the panel reported headroom the executor would refuse.
   */
  pending?: number | null;
  /** The exact refusal string the gate would emit, or null when clear. */
  block_reason?: string | null;
  /** "executor" = the gate's own arithmetic; anything else = degraded. */
  source?: string | null;
}

export interface StrategyVerdict {
  strategy_id?: string;
  registered?: boolean;
  enabled?: boolean;
  structural_blockers?: string[];
  alert?: { ok?: boolean; reason?: string | null };
  gate?: { allowed?: boolean; reasons?: string[] };
  /** The honesty label — paper-consistency gate, NOT an edge claim. */
  gate_label?: string;
  /**
   * P.91 release review — this mirrors `promotion_inputs.record_summary()`
   * EXACTLY: a `paper` block and a `backtest` block. It was previously typed
   * as a flat object with invented field names, so the panel read `record.n`
   * (always undefined) and told the operator "No closed paper trades
   * recorded yet" for every strategy, whatever its real record.
   *
   * Note `realized_sharpe_per_trade` is PER TRADE, not annualized — the two
   * are not interchangeable and the UI must not relabel one as the other.
   */
  record?: {
    paper?: {
      n?: number | null;
      first_entry?: string | null;
      last_exit?: string | null;
      total_pnl?: number | null;
      realized_sharpe_per_trade?: number | null;
      realized_slippage_bps_p50?: number | null;
    };
    backtest?: {
      strategy_id?: string;
      sharpe_net?: number | null;
      finished_at?: string | null;
      dsr?: number | null;
      verdict?: string | null;
      bar_source?: string | null;
      n_trades?: number | null;
    } | null;
  };
  can_enable_without_override?: boolean;
  error?: string;
}

export interface ReadinessStrategyRow {
  strategy_id: string;
  timeframe: string | null;
  sleeve_pct: number | null;
  requires_shorting: boolean;
  requires_options_routing: boolean;
  enabled: boolean;
  ramp: { week?: number; current_pct?: number; paused?: boolean } | null;
  verdict: StrategyVerdict;
}

export interface LiveReadiness {
  status: string;
  mode: string;
  now: string;
  cached: boolean;
  gates: ReadinessGate[];
  /** The five gates needed to CONNECT the account. */
  connect_ready: boolean;
  /**
   * P.107 — all SEVEN, including "armed for today" and the in-memory
   * engine-kill gate, required for every real-money order. (It said
   * "all six"; the seventh landed in P.105 F.)
   */
  orders_ready: boolean;
  /** P.96 — the executor's own order blockers (labels of every failing
   *  required gate). Rendered as the panel's "Blocking:" summary line. */
  blockers: string[];
  gates_error: string | null;
  account: AccountBlock;
  limits: LimitsBlock;
  alerts: AlertsBlock;
  pdt: PdtBlock;
  strategies: ReadinessStrategyRow[];
  enabled_live_count: number;
  migration_note: string | null;
  /**
   * P.105 C — non-null when TRA_DATA_DIR / DATABASE_URL is redirecting a
   * packaged build's state. Every gate below is then reading a different
   * database's answers, so a virgin panel must not be presented as the truth.
   */
  state_redirect_note?: string | null;
  /** P.105 D — the persisted LIVE toggle could not be read (gate 1 fails
   *  closed on that). Not the same thing as the operator turning it off. */
  live_toggle_unreadable?: { err?: string; at?: string } | null;
  honesty_note: string;
}

/** P.103 (G3) — the backend sends `{id, q}` (live_quiz.public_questions);
 *  the panel read `question`, so every question rendered blank. */
export interface QuizQuestion {
  id: string;
  q: string;
  /**
   * P.107 — the SHAPE of the answer, never the answer. The grader is an
   * exact string match after lowercasing and stripping spaces, so "1"
   * fails for "1%" and "3:55pm" fails for "15:55". Optional so the panel
   * degrades silently against an older backend.
   */
  hint?: string;
}
