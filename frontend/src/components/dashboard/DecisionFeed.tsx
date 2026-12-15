/**
 * DecisionFeed — the heartbeat of the dashboard.
 *
 * Subscribes to /api/audit/recent?action_prefix=STRATEGY_ (plus a few
 * other action families operators care about: HITL, BREAKER, KILL,
 * LLM_THESIS_*) and renders a scrolling list of human-readable lines.
 *
 *   14:32:15  ✓ BUY AAPL @ 195.40         strategy=MOMENTUM_DEMO conf=0.78
 *   14:32:08    PASS NVDA                 reason=spread_too_wide
 *   14:31:45  ✗ STOP HIT MSFT             -$8.20
 *
 * Polls every 2s; capped at 80 rows on screen with newest at top.
 */
import React, { useEffect, useMemo, useState } from "react";
import { Panel, Pill } from "../primitives";
import { useAuditRecent } from "../../lib/hooks/useAudit";
import {
  exitReasonLabel,
  fmtHoldSpan,
  fmtTimeLocal,
} from "../../lib/format";
import { displayNameFor } from "../../lib/strategy_catalog";
import type { AuditEntry } from "../../types/audit";

const FEED_LIMIT = 80;
export const RELEVANT_PREFIXES = [
  "STRATEGY_",
  // P.45 — the BASELINE virtual-book runner is what actually trades in
  // DEMO (the primary orchestrator's cited strategies stay quiet
  // outside RTH). Its audit rows are `BASELINE_STRATEGY_TRADE_SUBMITTED`
  // / `BASELINE_BOOK_PAUSED` — without this prefix the feed showed
  // none of DEMO's real activity and looked dead.
  "BASELINE_",
  "HITL_",
  "BREAKER",
  "DAILY_LOSS",
  "KILL",
  "LLM_THESIS_",
  // P.46.B.3 — operator-action audit trail. MODE_SWITCHED fires on
  // mode dropdown changes; CREDENTIAL_CHANGED fires when a key is
  // saved; DEMO_KILL_FLAG_CLEARED_ON_BOOT was added in P.45.AA but
  // didn't match any prefix until now.
  "MODE_SWITCHED",
  // P.103 — a switch that failed (reverted) and one whose switch back failed
  // too (nothing trading until a relaunch) never reached the feed.
  "MODE_SWITCH_",
  "CREDENTIAL_CHANGED",
  "DEMO_KILL_FLAG_",
  // P.46.E — DEMO_ORPHAN_TRADES_CLEANED_ON_BOOT (P.46.D) wasn't
  // covered by any prefix above; operator-visible boot event.
  "DEMO_ORPHAN_TRADES_",
  // P.46.G — DrawdownThrottle DEMO-bypass + boot-time stuck-state
  // sweep. DRAWDOWN_KILL_SKIPPED_DEMO + DEMO_STUCK_KILL_CLEARED_ON_BOOT
  // + DRAWDOWN_RECOVERY_OPERATOR_OVERRIDE all need to surface.
  "DRAWDOWN_",
  "DEMO_STUCK_KILL_",
  // P.48/P.83 — the report pipeline. The REPORT_ prefix covers
  // REPORT_FILE_WRITTEN, REPORT_GENERATION_FAILED (P.83 — failures were
  // previously silent), REPORT_EMAILED, REPORT_REGENERATE_REQUESTED, and
  // REPORTS_FOLDER_RESOLVED; BASELINE_*_REPORT_GENERATED covers
  // quarterly/seasonal.
  "REPORT_",
  // P.63.A — conviction graduation/demotion moments (the conviction
  // evaluator's _log_transition emits CONVICTION_GRADUATED / _DEMOTED).
  // Surfacing them lets the operator see WHEN a strategy earned (or lost)
  // primary capital, with the realized stats that drove the flip.
  "CONVICTION_",
  // P.63.C — data-feed health edges (the audit-cache loop emits these when
  // the market-data feed goes stale/degraded and when it recovers).
  "DATA_FEED_",
  // P.66 — operator reset of the total-P/L baseline (P.65 reset button /
  // endpoint emits ACCOUNT_PNL_BASELINE_RESET). Without this prefix the
  // reset never appeared in LIVE DECISIONS.
  "ACCOUNT_PNL_",
  // P.68.B — manual trade overrides (HUMAN_SELL / STOP_ADJUST / etc.). The
  // endpoint now executes the override and audits TRADE_OVERRIDE with the
  // outcome so an operator's manual action is visible + accountable.
  "TRADE_OVERRIDE",
  // P.80 — broker-truth fill sync. The Reconciler recovers fills the dead
  // trade-updates stream never delivered (RECONCILED_ENTRY_FILL /
  // RECONCILED_TRADE_CLOSED), surfaces OTHER installs' activity on the
  // shared paper account (RECONCILED_EXTERNAL_FILL — the "why did my
  // equity move when the bot did nothing?" answer), and records
  // evidence-based cancels (TRADE_MARKED_NEVER_FILLED). Before P.80 none
  // of these book changes appeared in LIVE DECISIONS at all.
  "RECONCILED_",
  "TRADE_MARKED_",
  // P.101 review 12 — a saved sleeve lock or reallocator cut that is not
  // a usable number is held at 0 on a relaunch or mode switch.
  "SLEEVE_LOCK_UNUSABLE_ON_REWIRE",
  "SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE",
  // P.89 — a broker close that did NOT execute (the phantom-close fix
  // keeps the row OPEN and retries; the operator must see it).
  "TRADE_CLOSE_",
  // P.100 review — a PAPER submit whose answer was lost (the LIVE variant
  // already matches "LIVE_").
  "SUBMIT_OUTCOME_",
  // P.99 — another program wrote to the audit log file; the app re-linked
  // the hash chain and says so.
  "AUDIT_CHAIN_",
  // P.99 INC-4/5 — how the previous run ended (installer, Windows ending the
  // session, or unexpectedly) and incidents resolved by hand or on their own.
  "PROCESS_RESTART_",
  // P.104 — a second copy of the app launched on top of a healthy one.
  // Not a restart and not a crash, so it needs its own prefix.
  "PROCESS_DUPLICATE_",
  // P.105 C — this build is reading state redirected by TRA_DATA_DIR /
  // DATABASE_URL, so the settings on screen are not the ones the operator
  // saved. (LIVE_TRADING_TOGGLE_UNREADABLE already matches "LIVE_".)
  "STATE_REDIRECTED",
  "INCIDENT_",
  // P.100 — the real-money path's own events. None of these matched a
  // prefix before, so a LIVE account blocked at the broker, a stalled
  // account read, a venue mismatch, a refused PDT entry, an unreadable
  // daily-counter store, or a boot that re-armed a strategy on a typed
  // override were all invisible in LIVE DECISIONS — on the surface an
  // operator watches while real money is at stake.
  "LIVE_",
];

/** P.99 — "down 3h 12m" from an outage in seconds; empty when unknown. */
function outageText(v: unknown): string {
  if (typeof v !== "number" || !Number.isFinite(v) || v < 0) return "";
  const m = Math.round(v / 60);
  if (m < 60) return `down ${m}m`;
  const h = Math.floor(m / 60);
  if (h < 48) return `down ${h}h ${m % 60}m`;
  return `down ${Math.floor(h / 24)}d ${h % 24}h`;
}

// P.24 — operator filter chips. Lets the user reduce noise during demo
// or while debugging a specific failure mode.
type FeedFilter = "ALL" | "BUY" | "SKIP" | "ERR";
const FEED_FILTER_KEY = "tra:decision-feed-filter";
const DEMO_MUTE_KEY = "tra:mute-demo-strategy";

function readStoredFilter(): FeedFilter {
  try {
    const v = localStorage.getItem(FEED_FILTER_KEY);
    if (v === "ALL" || v === "BUY" || v === "SKIP" || v === "ERR") return v;
  } catch {
    /* ignore */
  }
  return "ALL";
}

function readDemoMuted(): boolean {
  try {
    return localStorage.getItem(DEMO_MUTE_KEY) === "1";
  } catch {
    return false;
  }
}

function applyFilter(items: AuditEntry[], filter: FeedFilter): AuditEntry[] {
  if (filter === "ALL") return items;
  return items.filter((it) => {
    if (filter === "BUY")
      return (
        it.action === "STRATEGY_TRADE_SUBMITTED" ||
        it.action === "BASELINE_STRATEGY_TRADE_SUBMITTED"
      );
    if (filter === "SKIP") return it.action === "STRATEGY_PROPOSAL_SKIPPED";
    if (filter === "ERR") {
      return (
        it.action === "BREAKER_FIRED" ||
        it.action === "DAILY_LOSS_BREAKER_TRIPPED" ||
        it.action === "KILL_SWITCH_ENGAGED" ||
        it.action === "LLM_THESIS_REJECTED"
      );
    }
    return true;
  });
}

export interface DecisionFeedProps {
  onLatestTs?: (ts: string | null) => void;
  onActiveStrategy?: (id: string | null) => void;
  height?: number | string;
}

export function DecisionFeed({
  onLatestTs,
  onActiveStrategy,
  height = 420,
}: DecisionFeedProps) {
  // Poll once for ALL action families — server-side filtering is one
  // prefix only, so we fetch broadly and filter client-side. 80 rows is
  // tiny payload-wise.
  // P.50.C1 — 2s → 5s. No WS topic invalidates the audit key (verified:
  // Dashboard's WS map covers TRADES/KPI/EQUITY/… but not audit), so
  // worst-case feed latency goes 2s → 5s — acceptable for a review
  // feed, and 2.5× less polling load on an always-on dashboard.
  const audit = useAuditRecent({
    limit: 200,
    refetchIntervalMs: 5000,
  });

  const [rows, setRows] = useState<AuditEntry[]>([]);
  const [filter, setFilter] = useState<FeedFilter>(() => readStoredFilter());
  const [muteDemo, setMuteDemo] = useState<boolean>(() => readDemoMuted());
  // P.41.G G2 — when filter==SKIP, narrow further by skip reason. Empty
  // string = show all skip reasons. Reset whenever the parent filter
  // moves off SKIP so the secondary state can't stick.
  const [skipReason, setSkipReason] = useState<string>("");
  useEffect(() => {
    if (filter !== "SKIP") setSkipReason("");
  }, [filter]);

  // Persist filter + mute toggle so they survive reloads.
  useEffect(() => {
    try {
      localStorage.setItem(FEED_FILTER_KEY, filter);
    } catch {
      /* ignore */
    }
  }, [filter]);
  useEffect(() => {
    try {
      localStorage.setItem(DEMO_MUTE_KEY, muteDemo ? "1" : "0");
    } catch {
      /* ignore */
    }
  }, [muteDemo]);

  // P.24 — also listen for global "mute demo" toggles dispatched from
  // Strategy Lab (per pivot plan §P.24.3 gap U9). Strategy Lab fires a
  // window event so any subscriber can update — single source of truth
  // remains localStorage.
  useEffect(() => {
    function handler(e: Event) {
      const detail = (e as CustomEvent<{ muted: boolean }>).detail;
      if (typeof detail?.muted === "boolean") setMuteDemo(detail.muted);
    }
    window.addEventListener("tra:mute-demo", handler);
    return () => window.removeEventListener("tra:mute-demo", handler);
  }, []);

  // P.41.G G2 — derive top-5 skip reasons from the current dataset
  // so the secondary chip row only surfaces what's actually present.
  const skipReasonOptions = useMemo(() => {
    const items = audit.data?.items ?? [];
    const counts = new Map<string, number>();
    for (const it of items) {
      if (it.action !== "STRATEGY_PROPOSAL_SKIPPED") continue;
      const reason = (it.payload as Record<string, unknown> | undefined)
        ?.reason;
      if (typeof reason !== "string" || reason.length === 0) continue;
      counts.set(reason, (counts.get(reason) ?? 0) + 1);
    }
    return Array.from(counts.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, 5)
      .map(([reason]) => reason);
  }, [audit.data]);

  useEffect(() => {
    const items = audit.data?.items ?? [];
    const relevant = items.filter((it) =>
      RELEVANT_PREFIXES.some((p) => it.action.startsWith(p)),
    );
    const filtered = applyFilter(relevant, filter).filter((it) => {
      if (!muteDemo) return true;
      const sid = (it.payload as Record<string, unknown>)?.strategy_id;
      return sid !== "MOMENTUM_DEMO";
    }).filter((it) => {
      // G2 — secondary skip-reason gate, only when SKIP is the parent.
      if (filter !== "SKIP" || !skipReason) return true;
      const reason = (it.payload as Record<string, unknown> | undefined)
        ?.reason;
      return reason === skipReason;
    });
    const next = filtered.slice(0, FEED_LIMIT);
    setRows(next);
    if (onLatestTs) onLatestTs(next[0]?.ts ?? null);
    if (onActiveStrategy) {
      // Most recent strategy id seen — used by StatusCard.
      const latestStrat = relevant.find((it) =>
        typeof (it.payload as Record<string, unknown>)?.strategy_id === "string",
      );
      onActiveStrategy(
        ((latestStrat?.payload as Record<string, unknown>)?.strategy_id as
          | string
          | undefined) ?? null,
      );
    }
  }, [audit.data, onLatestTs, onActiveStrategy, filter, muteDemo, skipReason]);

  return (
    <Panel
      title="LIVE DECISIONS"
      meta={
        <div style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
          <FilterChips value={filter} onChange={setFilter} />
          {muteDemo ? (
            <Pill variant="warn" title="Demo strategy muted">
              DEMO MUTED
            </Pill>
          ) : null}
          <Pill variant={audit.error ? "warn" : audit.isLoading ? "warn" : "ok"} dot>
            {audit.error ? "WAITING" : audit.isLoading ? "…" : "LIVE"}
          </Pill>
        </div>
      }
      flush
    >
      {/* P.41.G G2 — secondary skip-reason chips. Only appears when
          SKIP is the parent filter AND the dataset contains skips. */}
      {filter === "SKIP" && skipReasonOptions.length > 0 ? (
        <div
          style={{
            display: "flex",
            gap: 4,
            flexWrap: "wrap",
            padding: "4px 12px 0",
            fontSize: "10px",
          }}
        >
          <ReasonChip
            active={!skipReason}
            onClick={() => setSkipReason("")}
          >
            all reasons
          </ReasonChip>
          {skipReasonOptions.map((r) => (
            <ReasonChip
              key={r}
              active={skipReason === r}
              onClick={() => setSkipReason(r)}
            >
              {r}
            </ReasonChip>
          ))}
        </div>
      ) : null}
      {rows.length === 0 ? (
        <div
          style={{
            padding: "var(--sp-4)",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            lineHeight: "var(--lh-relaxed)",
          }}
        >
          No decisions logged yet. Real audit rows appear here as strategies
          evaluate the market and place paper trades. Each strategy's status —
          UNLOCKED (trading, unproven), PROVEN (earned an edge), or LOCKED ($0)
          — is shown in WHAT'S RUNNING; see WHY IDLE if nothing is trading.
        </div>
      ) : (
        <ul
          style={{
            margin: 0,
            padding: 0,
            listStyle: "none",
            maxHeight: typeof height === "number" ? `${height}px` : height,
            overflowY: "auto",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xs)",
          }}
        >
          {rows.map((r) => (
            <FeedRow key={r.id} row={r} />
          ))}
        </ul>
      )}
    </Panel>
  );
}

function FilterChips({
  value,
  onChange,
}: {
  value: FeedFilter;
  onChange: (v: FeedFilter) => void;
}) {
  const opts: Array<{ key: FeedFilter; label: string; tip: string }> = [
    { key: "ALL", label: "ALL", tip: "All decisions" },
    { key: "BUY", label: "BUY", tip: "Successful trade entries only" },
    { key: "SKIP", label: "SKIP", tip: "Strategy proposal rejections only" },
    { key: "ERR", label: "ERR", tip: "Breakers, kills, LLM rejects" },
  ];
  return (
    <div
      role="tablist"
      aria-label="Decision feed filter"
      style={{ display: "inline-flex", gap: 2 }}
    >
      {opts.map((o) => {
        const active = value === o.key;
        return (
          <button
            key={o.key}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(o.key)}
            title={o.tip}
            style={{
              padding: "2px 6px",
              fontFamily: "var(--font-mono)",
              fontSize: "10px",
              letterSpacing: "0.08em",
              background: active ? "var(--bg-app)" : "transparent",
              color: active ? "var(--text-primary)" : "var(--text-tertiary)",
              border: "1px solid",
              borderColor: active
                ? "var(--text-primary)"
                : "var(--border-subtle)",
              borderRadius: "var(--r-sm)",
              cursor: "pointer",
            }}
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}

function ReasonChip({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      title={typeof children === "string" ? children : undefined}
      style={{
        padding: "1px 6px",
        fontFamily: "var(--font-mono)",
        fontSize: "10px",
        letterSpacing: "0.04em",
        background: active ? "var(--bg-panel-elevated)" : "transparent",
        color: active ? "var(--text-primary)" : "var(--text-tertiary)",
        border: "1px solid",
        borderColor: active ? "var(--cyan)" : "var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        cursor: "pointer",
        maxWidth: 200,
        whiteSpace: "nowrap",
        overflow: "hidden",
        textOverflow: "ellipsis",
      }}
    >
      {children}
    </button>
  );
}

// P.50.C2 — memoized: the feed re-renders on every poll, but TanStack
// Query's structural sharing keeps unchanged AuditEntry objects
// reference-stable, so memo skips re-rendering the ~80 identical rows.
const FeedRow = React.memo(function FeedRow({ row }: { row: AuditEntry }) {
  const { glyph, color, headline, detail } = renderRow(row);
  return (
    <li
      style={{
        display: "grid",
        gridTemplateColumns: "70px 18px 1fr",
        gap: "var(--sp-2)",
        alignItems: "baseline",
        padding: "5px var(--sp-3)",
        borderBottom: "1px solid var(--border-subtle)",
      }}
    >
      <span
        style={{ color: "var(--text-tertiary)" }}
        title="Your computer's local time"
      >
        {fmtTimeLocal(row.ts, { suffix: false })}
      </span>
      <span style={{ color, textAlign: "center" }}>{glyph}</span>
      <span style={{ color: "var(--text-secondary)" }}>
        <span style={{ color, fontWeight: 600 }}>{headline}</span>
        {detail && (
          <span
            style={{
              color: "var(--text-tertiary)",
              marginLeft: 6,
              fontSize: "10px",
            }}
          >
            {detail}
          </span>
        )}
      </span>
    </li>
  );
});

/** Translate machine-readable skip-reasons into plain English. The
 *  orchestrator stamps these on STRATEGY_PROPOSAL_SKIPPED audit rows;
 *  here we map them to something a human can read at a glance. */
function plainReason(raw: string | undefined): string {
  if (!raw) return "no reason recorded";
  // P.74 / P.76 — a conviction-gate skip means the strategy is LOCKED (either
  // not yet unlocked, or locked out after a poor realized record); it keeps
  // validating in the shadow book. Make it unmistakable.
  if (raw.startsWith("conviction_gate")) {
    return "held at $0 — strategy is LOCKED (not yet unlocked, or locked out after a poor record); it keeps shadow-trading the validation book until it re-proves an edge";
  }
  if (raw === "symbol_already_open") {
    return "already holding this symbol — not stacking another position";
  }
  if (raw === "risk_sizer_rejected") {
    return "size came out to 0 — likely insufficient equity or correlation cap";
  }
  if (raw === "executor_returned_none") {
    return "broker rejected the order";
  }
  if (raw.startsWith("superseded_by_")) {
    // P.74 — tolerate the optional P.63.D `_cost{n}bps` cost-aware-tiebreak
    // suffix (the old regex anchored on the conf number, so any suffix made it
    // fall through to the generic label, losing the winning strategy/conf).
    const m = raw.match(/^superseded_by_(.+)_conf_([\d.]+)(?:_cost([\d.]+)bps)?$/);
    if (m) {
      const costNote = m[3] ? `, symbol cost ~${m[3]}bps` : "";
      return `another strategy proposed the same trade with higher conf (${m[1]} @ ${m[2]})${costNote}`;
    }
    return "another strategy beat this proposal";
  }
  if (raw.startsWith("spread_too_wide")) return "bid-ask spread over the cap";
  if (raw.startsWith("regime")) return "regime gate blocked entry";
  if (raw.startsWith("earnings_window")) {
    return "earnings within 24h — gated";
  }
  if (raw.startsWith("cooldown")) return "still in per-symbol cooldown";
  if (raw.startsWith("daily_loss_cap")) return "daily loss cap reached";
  // P.74 — LIVE-only safety gates + de-risk throttles (latent until a strategy
  // graduates, but surfaced so a held real-capital order always explains why).
  if (raw.startsWith("equity_unavailable")) {
    return "account equity couldn't be read — sizing skipped for safety";
  }
  if (raw.includes("margin") || raw.includes("exposure")) {
    return "would breach the account exposure/margin cap";
  }
  if (raw.includes("ceiling")) {
    return "blocked by a LIVE safety ceiling (position / daily-risk / trade-count cap)";
  }
  if (raw.includes("throttle")) {
    return "strategy de-risked after a recent drawdown — sized down or skipped";
  }
  return raw.replace(/_/g, " ");
}

// P.78.C4 — best available human name for a strategy id; a missing id must
// say so instead of rendering a bare "?".
function stratName(sid: string | undefined): string {
  return sid ? displayNameFor(sid) : "(unnamed strategy)";
}

// P.78.C4 — "Strategy Registered" from STRATEGY_REGISTERED etc., for the
// unhandled-action default row.
function titleCaseAction(action: string): string {
  return action
    .toLowerCase()
    .split("_")
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
    .join(" ");
}

// P.98 C (K4) — a hold duration in seconds as "30d" / "4h", or "—" when the
// value is unknown (null, non-numeric or non-positive). Never a zero.
function isPositiveSeconds(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v) && v > 0;
}

function holdSpanOrDash(v: unknown): string {
  return isPositiveSeconds(v) ? fmtHoldSpan(v) : "—";
}

// P.98 C (K4) — which rule set the applied hold (backend HoldResolution.source).
function holdCapSourceLabel(v: unknown): string | null {
  if (typeof v !== "string" || v.length === 0) return null;
  switch (v) {
    case "registered":
      return "the strategy's design";
    case "platform_cap_multi_day":
      return "the platform multi-day cap";
    case "platform_cap_intraday":
      return "the platform default cap";
    case "tier_default":
      return "the price-tier default";
    default:
      return v.replace(/_/g, " ");
  }
}

/** P.103 (KR1) — the detail of a Start that lifted the kill but could not
 *  read or update the saved kill, for the mode it was pressed in. */
function storedKillLeftDetail(mode: unknown): string {
  const m = typeof mode === "string" && mode ? mode.toUpperCase() : null;
  const lead = "The saved kill could not be read or updated and was left as it is: ";
  if (m === "DEMO") {
    return (
      lead +
      "if a kill for DEMO is saved there, it comes back at the next engine " +
      "rebuild in DEMO (press Start again then); a relaunch in DEMO clears it."
    );
  }
  if (m) {
    return (
      lead +
      `if a kill for ${m} is saved there, it comes back at the next relaunch ` +
      `or engine rebuild in ${m} (press Start again then).`
    );
  }
  return (
    lead +
    "if a kill for the mode it was pressed in is saved there, it comes back " +
    "at the next relaunch or engine rebuild in that mode (press Start again then)."
  );
}

function renderRow(r: AuditEntry): {
  glyph: string;
  color: string;
  headline: string;
  detail: string;
} {
  const p = (r.payload || {}) as Record<string, unknown>;
  const sym = p.symbol as string | undefined;
  const side = p.side as string | undefined;
  const reason = p.reason as string | undefined;
  const conf = p.confidence as number | undefined;
  const strat = p.strategy_id as string | undefined;

  switch (r.action) {
    case "STRATEGY_TRADE_SUBMITTED": {
      const verb = side === "SELL" ? "Shorted" : "Bought";
      const tradeId = p.trade_id as number | undefined;
      // P.74 — surface the strategy's own entry rationale (the "why it entered":
      // e.g. "52wkhigh BUY META close=600 prox=0.98 sma50=550 atr=12") so every
      // placement explains itself in LIVE DECISIONS, not just "via STRAT · conf".
      const rationale = p.rationale as string | undefined;
      const detail = [
        strat ? `via ${strat}` : null,
        typeof conf === "number" ? `conf ${(conf * 100).toFixed(0)}%` : null,
        tradeId != null ? `#${tradeId}` : null,
        rationale ? `— ${rationale}` : null,
      ]
        .filter(Boolean)
        .join(" · ");
      // P.47 — SMALL_CAP_RUNNER trades get a 🚀 glyph + amber color
      // so the operator can spot runner entries at a glance vs the
      // green ✓ for routine strategy entries. Same payload shape.
      const isRunner = strat === "SMALL_CAP_RUNNER";
      return {
        glyph: isRunner ? "🚀" : "✓",
        color: isRunner ? "var(--amber)" : "var(--pos)",
        // P.41.J — replace `?` with explicit "(no symbol)" so an
        // audit row with a missing symbol reads as a known anomaly
        // instead of a placeholder. Backend now refuses to write
        // such rows via BaselineRunner._submit symbol guard.
        headline: `${verb} ${sym ?? "(no symbol)"}`,
        detail,
      };
    }
    // P.45 — the BASELINE virtual-book runner's trades. In DEMO this is
    // the bot's main activity; rendered amber to distinguish the
    // parallel virtual book from primary-orchestrator fills.
    case "BASELINE_STRATEGY_TRADE_SUBMITTED": {
      const verb = side === "SELL" ? "Shorted" : "Bought";
      const detail = [
        strat ? `via ${strat}` : null,
        typeof conf === "number" ? `conf ${(conf * 100).toFixed(0)}%` : null,
        "baseline book",
      ]
        .filter(Boolean)
        .join(" · ");
      return {
        glyph: "✓",
        color: "var(--amber)",
        headline: `${verb} ${sym ?? "(no symbol)"}`,
        detail,
      };
    }
    // P.45.Y — the symmetric close of BASELINE_STRATEGY_TRADE_SUBMITTED.
    // Colour by P&L sign so a sweep of closes reads at a glance.
    case "BASELINE_STRATEGY_TRADE_CLOSED": {
      const pnl = (p.pnl as number | undefined) ?? 0;
      const isWin = pnl >= 0;
      const pnlText = isWin
        ? `+$${pnl.toFixed(2)}`
        : `-$${Math.abs(pnl).toFixed(2)}`;
      return {
        glyph: isWin ? "✓" : "✗",
        color: isWin ? "var(--pos)" : "var(--neg)",
        headline: `Closed ${sym ?? "(no symbol)"} ${pnlText} (${exitReasonLabel(reason)})`,
        detail: strat ? `via ${strat}` : "",
      };
    }
    case "BASELINE_BOOK_PAUSED": {
      const dd = p.dd_pct as number | undefined;
      return {
        glyph: "⏸",
        color: "var(--amber)",
        headline: `Baseline book paused — ${strat ?? "strategy"} hit drawdown cap`,
        detail:
          typeof dd === "number" ? `${(dd * 100).toFixed(1)}% drawdown` : "",
      };
    }
    case "STRATEGY_PROPOSAL_SKIPPED":
      return {
        glyph: "🚫",
        color: "var(--text-tertiary)",
        headline: `Skipped ${sym ?? ""} — ${plainReason(reason)}`.trim(),
        detail: strat ? `strategy ${strat}` : "",
      };
    case "HITL_REVIEW_REQUESTED":
      return {
        glyph: "❓",
        color: "var(--info, #4a9eff)",
        headline: `Awaiting your approval — ${sym ?? ""} (${strat ?? "strategy"})`.trim(),
        detail: typeof conf === "number" ? `conf ${(conf * 100).toFixed(0)}%` : "",
      };
    // P.64.C — an APPROVED trade whose dispatch failed (it is NOT retried, to
    // avoid a double-submit) — surface it so the lost approval is visible.
    case "HITL_DISPATCH_FAILED":
      return {
        glyph: "⚠",
        color: "var(--neg)",
        headline: `Approved trade did NOT submit — ${sym ?? "(no symbol)"} (${strat ?? "strategy"})`,
        detail: (p.error as string | undefined) ?? "dispatch error",
      };
    case "BREAKER_FIRED":
    case "DAILY_LOSS_BREAKER_TRIPPED": {
      const pct = p.dd_pct as number | undefined;
      return {
        glyph: "🛑",
        color: "var(--neg)",
        headline: `Daily loss breaker tripped${
          typeof pct === "number" ? ` at ${pct.toFixed(1)}%` : ""
        }`,
        detail: reason ?? "",
      };
    }
    case "KILL_SWITCH_ENGAGED":
    // P.46.B.3 — the manual operator-via-UI kill emits the _API
    // variant. Render with the same bold-red style.
    case "KILL_SWITCH_ENGAGED_API": {
      // P.103 round 25 (API-1) — the row is written before the endpoint
      // decides whether the flatten is complete, so "flat-all complete" was
      // a claim nothing backed: a re-press landing while the first flatten
      // is still running carries zeros (and its KILL_SWITCH_INCOMPLETE row
      // is deliberately suppressed), and a press that finished with
      // positions it could not confirm closed read the same. The counts are
      // in this payload; the headline now follows them.
      const num = (v: unknown) => (v == null ? null : Number(v));
      const unverified = num(p.unverified);
      const notFlat =
        p.in_progress === true ||
        p.already_engaged === true ||
        p.own_book_read_failed === true ||
        unverified === null ||
        unverified > 0;
      return {
        glyph: "🛑",
        color: "var(--neg)",
        headline: notFlat
          ? "Kill switch engaged — flatten NOT confirmed"
          : "Kill switch engaged — flat-all complete",
        detail: reason ?? "",
      };
    }
    // P.46.B.3 — manual mode switch (DEMO/PAPER/LIVE).
    case "MODE_SWITCHED": {
      const old_mode = p.old_mode as string | undefined;
      const new_mode = p.new_mode as string | undefined;
      return {
        glyph: "↔",
        color: "var(--text-primary)",
        headline: `Mode switched ${old_mode ?? "(unknown)"} → ${new_mode ?? "(unknown)"}`,
        detail: "",
      };
    }
    // P.107 — a broker key swap stranded positions on the PREVIOUS
    // account. Deliberately NOT priced: the pre-P.107 code booked these at
    // a quote mid, writing a realized P&L no fill ever produced.
    case "RECONCILED_ORPHANED_ACCOUNT_CHANGED": {
      const sym = (p.symbol as string | undefined) ?? "(unknown)";
      return {
        glyph: "⚠",
        color: "var(--neg)",
        headline: `${sym} is still open on your PREVIOUS broker account`,
        detail:
          "the account key changed — this position was not closed and has no " +
          "recorded price or P&L. Close it at that account.",
      };
    }
    // P.107 — a SUCCESSFUL switch that walked away from open positions.
    // Every exit path is mode-scoped, so those rows are managed by nothing
    // here afterwards; only the broker-side bracket legs remain.
    case "MODE_SWITCH_ORPHANED_POSITIONS": {
      const old_mode = (p.old_mode as string | undefined) ?? "(unknown)";
      const n = Number(p.count ?? 0);
      const syms = Array.isArray(p.symbols) ? (p.symbols as string[]) : [];
      return {
        glyph: "⚠",
        color: "var(--neg)",
        headline: `${n} position${n === 1 ? "" : "s"} left open in ${old_mode} — this app no longer manages ${n === 1 ? "it" : "them"}`,
        detail: syms.length
          ? `${syms.join(", ")} · close at your broker, or switch back to ${old_mode}`
          : `close at your broker, or switch back to ${old_mode}`,
      };
    }
    // P.103 — a mode switch that failed and was reverted.
    case "MODE_SWITCH_FAILED": {
      const old_mode = (p.old_mode as string | undefined) ?? "(unknown)";
      const tried = (p.attempted_mode as string | undefined) ?? "(unknown)";
      // P.103 round 22 — "back on" only when the switch back rebuilt the old
      // mode (`revert_ok`). When it failed too, the red
      // MODE_SWITCH_REVERT_FAILED row says nothing is trading; an older row
      // with no `revert_ok` makes no claim.
      return {
        glyph: "⚠",
        color: "var(--amber)",
        headline:
          p.revert_ok === true
            ? `Mode switch to ${tried} failed — back on ${old_mode}`
            : `Mode switch to ${tried} failed`,
        detail: typeof p.reason === "string" ? p.reason : "",
      };
    }
    // P.103 (M1) — the switch back failed too: the engine is torn down.
    case "MODE_SWITCH_REVERT_FAILED": {
      const old_mode = (p.old_mode as string | undefined) ?? "(unknown)";
      const tried = (p.attempted_mode as string | undefined) ?? "(unknown)";
      return {
        glyph: "✗",
        color: "var(--neg)",
        headline: `Mode switch to ${tried} failed and ${old_mode} could not be rebuilt — nothing is trading`,
        // P.103 round 22 — an emergency, not a pause: KILL and the
        // daily-loss breaker are down until the relaunch.
        // P.103 round 23 (surfaces#0) — an intraday position's stop and
        // target expire at the close, and a resting entry can fill; DEMO's
        // positions are virtual.
        detail:
          (typeof p.reason === "string" ? `${p.reason} · ` : "") +
          (old_mode === "DEMO"
            ? "relaunch the app to trade again: KILL and the daily-loss breaker " +
              "are down (DEMO's positions are virtual)"
            : "relaunch the app now: KILL and the daily-loss breaker are down; " +
              "open positions keep only the stop and target orders already at " +
              "the broker (an intraday position's expire at the close), and a " +
              "resting entry order can fill"),
      };
    }
    // P.76 — the one-time start-unlocked seed: strategies begin holding paper
    // capital (UNLOCKED) and are LOCKED later if they prove poor.
    case "CONVICTION_UNLOCK_SEEDED": {
      const ids = Array.isArray(p.unlocked)
        ? (p.unlocked as string[])
        : [];
      return {
        glyph: "🔓",
        color: "var(--cyan)",
        headline: `${ids.length} ${ids.length === 1 ? "strategy" : "strategies"} unlocked to start trading paper capital`,
        detail:
          ids.length > 0
            ? `${ids.slice(0, 6).join(", ")}${ids.length > 6 ? "…" : ""}`
            : "",
      };
    }
    // P.63.A — conviction graduation/demotion (the moment a strategy earns
    // or loses primary capital, with the realized stats that drove it).
    case "CONVICTION_GRADUATED": {
      const sid = p.strategy_id as string | undefined;
      const n = p.n as number | undefined;
      const exp = p.expectancy as number | undefined;
      const shp = p.sharpe as number | undefined;
      const expS = exp != null ? `${exp >= 0 ? "+" : ""}${exp.toFixed(2)}` : "—";
      return {
        glyph: "⬆",
        color: "var(--pos)",
        headline: `${stratName(sid)} graduated → PROVEN (earned an edge — holds capital)`,
        detail: `n=${n ?? "—"} · expectancy ${expS} · Sharpe ${shp != null ? shp.toFixed(2) : "—"}`,
      };
    }
    case "CONVICTION_DEMOTED": {
      const sid = p.strategy_id as string | undefined;
      const n = p.n as number | undefined;
      const exp = p.expectancy as number | undefined;
      const expS = exp != null ? `${exp >= 0 ? "+" : ""}${exp.toFixed(2)}` : "—";
      return {
        glyph: "⬇",
        color: "var(--neg)",
        headline: `${stratName(sid)} demoted → LOCKED ($0 until it re-earns an edge)`,
        detail: `n=${n ?? "—"} · expectancy ${expS}`,
      };
    }
    // P.63.D — per-strategy micro-throttle (de-risk a single strategy on a
    // rolling-drawdown breach; never a kill). Payload carries strategy_id /
    // rolling_dd_pct / reduced_mult / mode / window.
    case "STRATEGY_MICRO_THROTTLED": {
      const sid = p.strategy_id as string | undefined;
      const mult = p.reduced_mult as number | undefined;
      const dd = p.rolling_dd_pct as number | undefined;
      const sizePct = mult != null ? `${(mult * 100).toFixed(0)}%` : "reduced";
      return {
        glyph: "🔻",
        color: "var(--amber)",
        headline: `${stratName(sid)} de-risked to ${sizePct} size`,
        detail: dd != null ? `rolling DD ${(dd * 100).toFixed(1)}%` : "",
      };
    }
    case "STRATEGY_MICRO_RESTORED": {
      const sid = p.strategy_id as string | undefined;
      const dd = p.rolling_dd_pct as number | undefined;
      return {
        glyph: "✓",
        color: "var(--pos)",
        headline: `${stratName(sid)} restored to full size`,
        detail: dd != null ? `DD recovered to ${(dd * 100).toFixed(1)}%` : "",
      };
    }
    // P.75 (B5) — a strategy self-disabling (lifecycle/cost-governor/pairs
    // kill) is a real risk event; without a case it fell through to the grey
    // default, dropping the reason. Surface it plainly.
    case "STRATEGY_AUTO_DISABLED": {
      const sid = p.strategy_id as string | undefined;
      const reason = p.reason as string | undefined;
      return {
        glyph: "⏹",
        color: "var(--amber)",
        headline: `${stratName(sid)} auto-disabled`,
        detail: reason ?? "no longer trading",
      };
    }
    // P.63.C — data-feed health edges.
    case "DATA_FEED_DEGRADED": {
      // P.103 (CG1) — when the websocket stream stopped, the broker's
      // last-bar stamp is kept fresh by the REST poll: "last real bar 37s
      // old" read as a live feed while the core symbols had no stream bar
      // for 10+ minutes. Name the stream and show the row's own note.
      const age = p.bar_age_s as number | undefined;
      const note = typeof p.note === "string" ? p.note : "";
      if (p.core_stream_stopped === true) {
        const coreAge = p.core_bar_age_s as number | null | undefined;
        return {
          glyph: "📡",
          color: "var(--neg)",
          headline: "Market-data feed degraded — the websocket stream stopped",
          detail:
            note ||
            (coreAge != null
              ? `newest core bar from the stream ended ${coreAge}s ago`
              : "no core bar from the stream"),
        };
      }
      return {
        glyph: "📡",
        color: "var(--neg)",
        headline: "Market-data feed degraded",
        detail:
          (age != null ? `last real bar ${age}s old` : "stale/simulated prices") +
          (note ? ` · ${note}` : ""),
      };
    }
    case "DATA_FEED_RECOVERED":
      // P.103 (feed#2) — a row written off hours carries a note that the
      // stream is not judged (and how old its last bar is).
      // P.103 round 22 — such a row is written because the check stopped
      // judging at the close, not because the feed recovered: a neutral
      // "not judged" row (round 21 headlined a green "recovered").
      // P.103 round 23 (surfaces#2) — the stream is also not judged in
      // the open's first 10 minutes, IN market hours: a real recovery there
      // is a recovery, and the payload says which it is.
      // P.103 round 25 — a row written before the payload carried that
      // field does NOT say which, so it is no longer guessed from the row's
      // time: that guess read the 16:00 ET row the close's own clock flip
      // writes as the open's first minutes (its boundary counts 16:00 as in
      // hours) and headlined it green, and it tie-broke to the reassuring
      // headline whenever the guess was unclear.
      if (p.core_stream_stopped === null && typeof p.note === "string") {
        if (p.stream_not_judged === "opening_minutes") {
          return {
            glyph: "📡",
            color: "var(--pos)",
            headline:
              "Market-data feed recovered (the stream itself is not judged " +
              "until 10 minutes after the open)",
            detail: p.note,
          };
        }
        return {
          glyph: "📡",
          color: "var(--text-secondary)",
          headline: "Market-data feed not judged — outside market hours",
          detail: p.note,
        };
      }
      return {
        glyph: "📡",
        color: "var(--pos)",
        headline: "Market-data feed recovered",
        detail: typeof p.note === "string" ? p.note : "",
      };
    // P.99 — another program appended to the audit log file. The app linked
    // the hash chain to that entry so the file still verifies.
    case "AUDIT_CHAIN_FOREIGN_WRITE_DETECTED": {
      const file = p.file as string | undefined;
      return {
        glyph: "⚠",
        color: "var(--amber)",
        headline: "Another program wrote to the audit log",
        detail: file
          ? `${file} — chain re-linked, the file still verifies`
          : "chain re-linked, the file still verifies",
      };
    }
    // P.99 INC-4 — how the previous run ended. An installer upgrade and a
    // Windows shutdown or restart are expected; only the last one alarms.
    case "PROCESS_RESTART_BY_INSTALLER":
      return {
        glyph: "↻",
        color: "var(--text-secondary)",
        headline: "Restarted by the installer (upgrade)",
        detail: "",
      };
    case "PROCESS_RESTART_AFTER_OS_SESSION_END": {
      const kind = p.session_end_kind as string | undefined;
      return {
        glyph: "↻",
        color: "var(--amber)",
        headline: "Restarted after Windows ended the session",
        detail: [kind, outageText(p.outage_s)].filter(Boolean).join(" · "),
      };
    }
    case "PROCESS_RESTART_UNEXPECTED": {
      const cause = p.cause as string | undefined;
      const why =
        cause === "pc_restarted_or_lost_power"
          ? "the PC restarted or lost power"
          : cause === "app_process_died"
            ? "the app stopped while the PC stayed on"
            : "cause unknown";
      return {
        glyph: "⚠",
        color: "var(--neg)",
        headline: "App restarted unexpectedly",
        detail: [why, outageText(p.outage_s)].filter(Boolean).join(" · "),
      };
    }
    // P.104 — a duplicate launch, NOT a crash. Amber, never red: the
    // healthy instance kept trading and this copy stood down.
    case "PROCESS_DUPLICATE_LAUNCH":
      return {
        glyph: "⧉",
        color: "var(--amber)",
        headline: "Duplicate app launch — the running copy was unaffected",
        detail: "a second copy started on top of a healthy one and stood down",
      };
    // P.105 C — the app is reading a different machine's state. Every
    // setting on screen, the LIVE toggle included, is being read from
    // somewhere other than where the operator saved it.
    case "STATE_REDIRECTED": {
      const env = Array.isArray(p.env) ? (p.env as string[]).join(", ") : "";
      return {
        glyph: "⤳",
        color: "var(--neg)",
        headline: "Running against redirected state",
        detail: env
          ? `${env} is set — saved settings (LIVE toggle included) are not being read`
          : "saved settings are not being read",
      };
    }
    // P.105 D — the persisted LIVE toggle could not be READ. Gate 1 fails
    // closed on that, which is correct; it is not the operator turning
    // LIVE off, and nothing said so before.
    case "LIVE_TRADING_TOGGLE_UNREADABLE": {
      const err = (p.err as string | undefined) ?? "";
      return {
        glyph: "⚠",
        color: "var(--neg)",
        headline: "LIVE toggle unreadable — real-money orders refused",
        detail: err
          ? `${err} — your saved setting has not been changed`
          : "your saved setting has not been changed",
      };
    }
    // P.99 INC-5 — incidents closed by the operator or on their own.
    case "INCIDENT_RESOLVED": {
      const note = p.note as string | undefined;
      return {
        glyph: "✓",
        color: "var(--pos)",
        headline: "Incident resolved",
        detail: note ?? "",
      };
    }
    case "INCIDENT_AUTO_RESOLVED": {
      const what = p.incident_action as string | undefined;
      return {
        glyph: "✓",
        color: "var(--pos)",
        headline: "Incident closed automatically",
        detail: what
          ? `${what.replaceAll("_", " ").toLowerCase()} — the condition cleared`
          : "the condition cleared",
      };
    }
    // P.66 — operator reset the total-P/L baseline ("start from here").
    case "ACCOUNT_PNL_BASELINE_RESET": {
      const nb = p.new_baseline as number | undefined;
      return {
        glyph: "♻",
        color: "var(--text-secondary)",
        headline: "Total P/L reset — counting from $0",
        detail: nb != null ? `new baseline $${nb.toFixed(2)}` : "",
      };
    }
    // P.68.B — manual trade override (operator action). The endpoint executes
    // the override when the engine is wired; status reflects the real outcome.
    case "TRADE_OVERRIDE": {
      const kind = (p.kind as string | undefined) ?? "override";
      const st = (p.status as string | undefined) ?? "";
      const tradeId = p.trade_id as number | undefined;
      const ok = st === "executed";
      return {
        glyph: ok ? "✋" : "⚠",
        color: ok ? "var(--text-primary)" : "var(--neg)",
        headline: `Override ${kind}${tradeId != null ? ` · trade #${tradeId}` : ""}`,
        detail:
          st === "executed"
            ? "executed"
            : st === "recorded_pending"
              ? "recorded — engine not wired, not executed"
              : `not applied${p.error ? ` (${String(p.error)})` : ""}`,
      };
    }
    // P.80 — broker-truth fill sync: the reconciler recovered a fill the
    // dead trade-updates stream never delivered (shared-account limitation).
    case "RECONCILED_ENTRY_FILL": {
      const px = p.entry_price as number | undefined;
      return {
        glyph: "✓",
        color: "var(--pos)",
        headline: `Entry fill confirmed: ${p.side ?? ""} ${sym ?? "(no symbol)"}${
          px != null ? ` @ $${px.toFixed(2)}` : ""
        }`,
        detail: "recovered from broker order history",
      };
    }
    case "RECONCILED_TRADE_CLOSED": {
      const pnl = (p.pnl as number | null | undefined) ?? null;
      const isWin = (pnl ?? 0) >= 0;
      const pnlText =
        pnl == null
          ? "(P/L unresolved)"
          : isWin
            ? `+$${pnl.toFixed(2)}`
            : `-$${Math.abs(pnl).toFixed(2)}`;
      return {
        glyph: isWin && pnl != null ? "✓" : "✗",
        color: pnl == null ? "var(--text-secondary)" : isWin ? "var(--pos)" : "var(--neg)",
        headline: `Closed ${sym ?? "(no symbol)"} ${pnlText} (${exitReasonLabel(reason)})`,
        detail: "recovered from broker order history",
      };
    }
    // P.98 C (K4) — the primary orchestrator closed a position because its
    // max hold lapsed (written once, after the broker close succeeded). The
    // row names the hold the strategy DESIGNED next to the hold APPLIED to
    // this position, so a horizon the platform — not the design — chose is
    // visible here. An unknown design reads "—"; the applied value never
    // stands in for it.
    case "STRATEGY_MAX_HOLD_CLOSED": {
      const tradeId = p.trade_id as number | undefined;
      const truncated = p.hold_truncated === true;
      const age = p.age_seconds;
      const capSource = holdCapSourceLabel(p.hold_cap_source);
      const detail = [
        truncated
          ? "CAPPED — the applied hold is shorter than the strategy's registered design"
          : null,
        strat ? `via ${stratName(strat)}` : null,
        isPositiveSeconds(age) ? `held ${fmtHoldSpan(age)}` : null,
        capSource ? `hold set by ${capSource}` : null,
        tradeId != null ? `trade #${tradeId}` : null,
      ]
        .filter(Boolean)
        .join(" · ");
      return {
        glyph: "⏱",
        color: truncated ? "var(--amber)" : "var(--text-primary)",
        headline: `Closed ${sym ?? "(no symbol)"} — max hold reached (designed ${holdSpanOrDash(
          p.max_hold_seconds_registered,
        )}, applied ${holdSpanOrDash(p.max_hold_seconds_applied)})`,
        detail,
      };
    }
    // P.80 — activity on the shared paper account that did NOT come from
    // this bot (another install's fill, an external liquidation). This is
    // the "why did my equity move when the bot did nothing?" answer.
    case "RECONCILED_EXTERNAL_FILL": {
      const px = p.price as number | undefined;
      const qty = p.qty as number | undefined;
      // P.89 — WHICH system placed it (parsed from the order's
      // tra-<instance8>- client_order_id stamp).
      const origin = p.origin_system as string | undefined;
      return {
        glyph: "📥",
        color: "var(--text-secondary)",
        headline: `External account activity: ${p.side ?? ""} ${qty ?? ""} ${
          sym ?? "(no symbol)"
        }${px != null ? ` @ $${px.toFixed(2)}` : ""}`,
        detail: `placed by ${origin ?? "unknown system"} — shared paper account, not this bot's decision`,
      };
    }
    // P.89 — a position the broker still held behind a "closed" book row
    // (a close that never executed) was re-adopted for management.
    case "RECONCILED_ORPHAN_READOPTED": {
      const qty = p.qty as number | undefined;
      // P.99 — a CANCELED prior row means the book gave up on an entry that
      // filled after all; the default text is for a close that never executed.
      if (p.prior_status === "CANCELED") {
        return {
          glyph: "⚠",
          color: "var(--warn, var(--text-secondary))",
          headline: `Re-adopted ${qty ?? ""} ${sym ?? "(no symbol)"} — the entry filled after the book marked it canceled`,
          detail: "row re-opened; the bot now manages the position",
        };
      }
      return {
        glyph: "⚠",
        color: "var(--warn, var(--text-secondary))",
        headline: `Re-adopted ${qty ?? ""} ${sym ?? "(no symbol)"} — broker still held it after a failed close`,
        detail: "row re-opened; the bot resumes managing it and will retry the close",
      };
    }
    // P.89 — a close the broker refused; the row stays OPEN and retries.
    case "TRADE_CLOSE_FAILED": {
      const tradeId = p.trade_id as number | undefined;
      // P.99 — an entry whose cancel the broker has not confirmed holds no
      // position unless it filled; saying "position still live" could send
      // the operator to sell shares that belong to another install.
      if (p.pending_entry === true) {
        return {
          glyph: "⚠",
          color: "var(--amber)",
          headline: `Entry cancel unconfirmed for ${sym ?? "(no symbol)"} — no fill booked`,
          detail: `${typeof p.note === "string" ? p.note : "check the order at the broker"}${tradeId != null ? ` · trade #${tradeId}` : ""}`,
        };
      }
      return {
        glyph: "✗",
        color: "var(--neg)",
        headline: `Close FAILED for ${sym ?? "(no symbol)"} — position still live`,
        detail: `retrying every tick${tradeId != null ? ` · trade #${tradeId}` : ""}`,
      };
    }
    // P.80 — evidence-based cancel: the broker confirmed the order
    // terminally never filled (this can no longer fire on sm_state alone).
    case "TRADE_MARKED_NEVER_FILLED": {
      const tradeId = p.trade_id as number | undefined;
      return {
        glyph: "⚠",
        color: "var(--warn, var(--text-secondary))",
        headline: `${sym ?? "(no symbol)"} order never filled — canceled`,
        detail: `broker status: ${p.order_status ?? "unknown"}${
          tradeId != null ? ` · trade #${tradeId}` : ""
        }`,
      };
    }
    // P.46.B.3 — credential change (always redacted).
    case "CREDENTIAL_CHANGED": {
      const key = p.key as string | undefined;
      const redacted = p.redacted_value as string | undefined;
      return {
        glyph: "🔑",
        color: "var(--text-primary)",
        headline: `Credential updated: ${key ?? "(unknown)"}`,
        detail: redacted ? `value ${redacted}` : "",
      };
    }
    // P.46.D — boot-time stuck-trade cleanup.
    case "DEMO_ORPHAN_TRADES_CLEANED_ON_BOOT": {
      const count = p.count as number | undefined;
      return {
        glyph: "🧹",
        color: "var(--text-secondary)",
        headline: `Cleaned ${count ?? "—"} stuck DEMO trades on boot`,
        detail: "",
      };
    }
    // P.45.AA — boot-time DEMO kill-flag cleanup.
    case "DEMO_KILL_FLAG_CLEARED_ON_BOOT":
      return {
        glyph: "🧹",
        color: "var(--text-secondary)",
        headline: "Cleared stale DEMO kill flag on boot",
        detail: (p.tier as string) ?? "",
      };
    // P.100 P0.2 — the flatten finished with positions it could NOT
    // confirm closed. The kill IS engaged; "flat" is not established.
    case "KILL_SWITCH_INCOMPLETE": {
      const un = (p.unverified as number | null) ?? null;
      const restFilled = Number(p.pending_entries_rest_filled_shares ?? 0) || 0;
      const restRows = Number(p.pending_entries_rest_filled ?? 0) || 0;
      // P.101 review 17 — each bit follows its count (the kill note does).
      const cnt = (v: unknown) => Number(v ?? 0) || 0;
      const uncancelled = cnt(p.residual_entries_uncancelled);
      const partial = cnt(p.residual_entries_partially_filled);
      const filledUnowned = cnt(p.residual_entries_filled_unowned);
      const residualUnread = cnt(p.residual_entries_unread);
      const fillsUnread = cnt(p.entry_fills_unread);
      const pendingUnfilled = cnt(p.pending_entries_unfilled_uncancelled);
      const breakerRefused = cnt(p.pending_entries_breaker_refused);
      const restWorking = cnt(p.pending_entries_rest_working);
      const elsewhereShares = cnt(p.closed_elsewhere_fills_unconfirmed_shares);
      const elsewhereRows = cnt(p.closed_elsewhere_fills_unconfirmed);
      const restUnread = Math.min(cnt(p.pending_entries_rest_working_unread), restWorking);
      const guardsNotSent = cnt(p.closes_not_sent_guards_unread);
      const bits = [
        un != null ? `${un} unconfirmed` : null,
        p.timeouts ? `${p.timeouts} timed out` : null,
        p.not_attempted ? `${p.not_attempted} not attempted` : null,
        p.budget_expired ? "budget expired" : null,
        p.breaker_open ? "broker breaker open" : null,
        // P.101 review 12/13/14 — an entry order that may still fill, and
        // shares an entry bought after the kill settled it (not closed).
        // P.101 review 18 — by their counts too.
        breakerRefused > 1
          ? `${breakerRefused} entry orders may not have been cancelled (broker breaker) and may still fill`
          : breakerRefused
            ? "an entry order may not have been cancelled (broker breaker) and may still fill"
            : null,
        restWorking > 1
          ? `parts of ${restWorking} entry orders may still be working`
          : restWorking
            ? "part of an entry order may still be working"
            : null,
        // P.101 review 19 — of those, what could not be read.
        restUnread > 1
          ? `${restUnread} of them could not be read (fills unknown)`
          : restUnread
            ? restWorking > 1
              ? "one of them could not be read (fills unknown)"
              : "it could not be read (fills unknown)"
            : null,
        // P.101 review 15 — an unfilled entry the kill could not cancel.
        // P.101 review 17 — "not confirmed cancelled" (an accepted cancel
        // can leave it working), counted.
        uncancelled > 1
          ? `${uncancelled} unfilled entry orders were not confirmed cancelled and may still fill`
          : uncancelled
            ? "an unfilled entry order was not confirmed cancelled and may still fill"
            : null,
        // P.101 review 17 — an open trade's unfilled entry still working.
        pendingUnfilled > 1
          ? `${pendingUnfilled} unfilled entry orders of open trades were not confirmed cancelled`
          : pendingUnfilled
            ? "an unfilled entry order of an open trade was not confirmed cancelled"
            : null,
        // P.101 review 16 — this install's entry orders of no open trade,
        // and an open-order list the kill could not read.
        // P.101 review 19 — not 'left working' (its cancel may not have
        // ended it).
        partial > 1
          ? `${partial} partly filled entry orders with no open trade may still be working`
          : partial
            ? "a partly filled entry order with no open trade may still be working"
            : null,
        filledUnowned > 1
          ? `${filledUnowned} entry orders filled with no open trade (not closed by the kill)`
          : filledUnowned
            ? "an entry order filled with no open trade (not closed by the kill)"
            : null,
        // P.101 review 17 — reads the kill could not make.
        // P.101 review 18 — also one whose cancel failed or was never sent.
        residualUnread > 1
          ? `${residualUnread} entry orders with no open trade were not confirmed cancelled or read (may have filled)`
          : residualUnread
            ? "an entry order with no open trade was not confirmed cancelled or read (may have filled)"
            : null,
        fillsUnread > 1
          ? `the entry orders of ${fillsUnread} closed trades could not be read`
          : fillsUnread
            ? "the entry order of a closed trade could not be read"
            : null,
        p.open_orders_unread ? "the open-order list could not be read" : null,
        // P.101 review 15 — "filled" (a short entry sells), plural entries.
        // P.101 review 17 — measured against what was closed for the trade
        // (its legs or another path may have closed it, not the kill).
        restFilled > 0
          ? `${restFilled} share${restFilled === 1 ? "" : "s"} ${restRows > 1 ? `${restRows} entries` : "an entry"} filled beyond what was closed for ${restRows > 1 ? "their trades" : "its trade"} ${restFilled === 1 ? "was" : "were"} not closed`
          : restRows > 0
            ? `${restRows > 1 ? "entries" : "an entry"} filled beyond what was closed for ${restRows > 1 ? "their trades" : "its trade"}; not closed`
            : null,
        // P.101 review 18 — past a trade closed outside the kill: may still
        // be held (that close may have covered them).
        elsewhereShares > 0
          ? `${elsewhereShares} share${elsewhereShares === 1 ? "" : "s"} ${elsewhereRows > 1 ? `${elsewhereRows} entries` : "an entry"} filled beyond ${elsewhereRows > 1 ? "their trades" : "its trade"} may still be held (closed outside the kill)`
          : elsewhereRows > 0
            ? `${elsewhereRows > 1 ? "entries" : "an entry"} filled beyond ${elsewhereRows > 1 ? "their trades" : "its trade"}; may still be held (closed outside the kill)`
            : null,
        // P.101 review 19 — no close sent: the stored close guards could not
        // be read (never a close in flight).
        guardsNotSent > 1
          ? `no close sent for ${guardsNotSent} trades (close records unreadable)`
          : guardsNotSent
            ? "no close sent for a trade (close records unreadable)"
            : null,
      ].filter(Boolean);
      // P.101 review 14 — the app has no OPEN ORDERS panel.
      // P.101 review 19 — the same counts the bits use.
      const entryLive = Boolean(
        breakerRefused ||
          restWorking ||
          uncancelled ||
          pendingUnfilled ||
          partial ||
          residualUnread ||
          p.open_orders_unread,
      );
      return {
        glyph: "⚠",
        color: "var(--neg)",
        headline: "Kill engaged — but NOT confirmed flat",
        detail: `${bits.join(" · ")} — check OPEN POSITIONS and your broker${entryLive ? " (including its open orders)" : ""}`,
      };
    }
    // P.100 P0.4 — the persisted LIVE daily counters are unreadable, so
    // today's risk/trade budget is unknown and every LIVE entry is refused.
    case "LIVE_DAILY_COUNTERS_UNAVAILABLE":
      return {
        glyph: "⚠",
        color: "var(--neg)",
        headline: "LIVE daily counters unreadable — entries refused",
        detail: `${(p.error as string) ?? "unknown"} — refusing until it recovers`,
      };
    // P.100 review C06 — the override lapsed while the app was running and
    // the gate still refuses the strategy, so it was stood down.
    case "LIVE_PROMOTION_OVERRIDE_EXPIRED":
      return {
        glyph: "⏹",
        color: "var(--neg)",
        headline: `${(p.strategy_id as string) ?? "A strategy"} stood down — typed override expired`,
        detail: "the promotion gate still refuses it; re-arm from Go LIVE if intended",
      };
    // P.100 review C00/C22 — an order was SENT but its answer was lost and
    // the follow-up lookup could not confirm it. It is counted against the
    // caps and new entries on the symbol are held — for up to 15 minutes
    // (persisted, so a restart keeps the hold; P.100 verification V20).
    case "LIVE_SUBMIT_OUTCOME_UNKNOWN":
    case "SUBMIT_OUTCOME_UNKNOWN":
      return {
        glyph: "⚠",
        color: "var(--neg)",
        headline: `${p.side ?? ""} ${p.qty ?? "?"} ${sym ?? "(no symbol)"} — order outcome unknown`.trim(),
        detail: "sent, but the broker's answer was lost — check your broker now; new entries on this symbol are held for up to 15 minutes",
      };
    // P.100 review C01 — a close was SENT but its answer was lost. It is
    // deliberately not re-sent until the broker shows no close landed.
    case "TRADE_CLOSE_OUTCOME_UNKNOWN":
      return {
        glyph: "⚠",
        color: "var(--neg)",
        headline: `Close of ${sym ?? "(no symbol)"} — outcome unknown`,
        detail: "sent, but the answer was lost; it will not be re-sent until the broker confirms no close landed",
      };
    // P.100 verification V02 — the close whose answer was lost turned out to
    // have FILLED; the row was closed from the broker's own fill.
    case "TRADE_CLOSE_OUTCOME_RECOVERED": {
      const pnl = typeof p.pnl === "number" ? p.pnl : null;
      return {
        glyph: pnl === null ? "✓" : pnl >= 0 ? "✓" : "✗",
        color: pnl === null ? "var(--text-secondary)" : pnl >= 0 ? "var(--pos)" : "var(--neg)",
        headline: `Close of ${sym ?? "(no symbol)"} confirmed at the broker${
          pnl === null ? "" : ` ${pnl >= 0 ? "+" : "-"}$${Math.abs(pnl).toFixed(2)}`
        }`,
        detail: "its answer had been lost; the broker shows it filled, so the row is closed from that fill",
      };
    }
    // P.100 verification V15 — armed for real money with no arming record on
    // file, and the gate refuses it.
    case "LIVE_ARMING_RECORD_MISSING":
      return {
        glyph: "⏹",
        color: "var(--neg)",
        headline: `${(p.strategy_id as string) ?? "A strategy"} stood down — no arming record on file`,
        detail: "the promotion gate refuses it; re-arm from Go LIVE if intended",
      };
    // P.100 B4 — a boot re-armed real money on a persisted typed override.
    case "LIVE_PROMOTION_OVERRIDE_REPLAYED":
      return {
        glyph: "⚠",
        color: "var(--amber)",
        headline: `${(p.strategy_id as string) ?? "A strategy"} re-armed on a typed override`,
        detail: "the promotion gate still refuses it",
      };
    // P.45.AA — operator clicked Clear flag in SettingsDrawer.
    case "LIVE_TRADING_KILL_FLAG_CLEARED":
      return {
        glyph: "✓",
        color: "var(--pos)",
        headline: "Live-trading kill flag cleared by operator",
        detail: "",
      };
    // P.72 — /api/control/start successfully cleared an engaged kill
    // switch (the Clear & Resume path now calls KillSwitch.reset()).
    case "KILL_SWITCH_CLEARED_API":
      return {
        glyph: "✓",
        color: "var(--pos)",
        headline: "Kill switch cleared — trading resumed by operator",
        // P.101 review 20 — the stored kill could not be read or updated
        // and was left as it is.
        // P.103 (KR1) — name the mode the Start was pressed in (the feed is
        // not filtered by mode: "this mode" read as the mode on screen), and
        // in DEMO say what is true there (a relaunch clears DEMO's saved kill).
        detail:
          p.stored_kill_row_unchanged === true
            ? storedKillLeftDetail(p.mode)
            : "",
      };
    // P.45.AA — DailyLossBreaker writing or skipping the kill flag.
    case "DAILY_LOSS_KILL_FLAG_WRITTEN":
      return {
        glyph: "⚠",
        color: "var(--neg)",
        headline: `Daily-loss kill flag written (${p.tier ?? "unknown tier"})`,
        detail: typeof p.loss_pct === "number"
          ? `loss ${(p.loss_pct * 100).toFixed(2)}%`
          : "",
      };
    case "DAILY_LOSS_KILL_FLAG_SKIPPED_DEMO":
      return {
        glyph: "·",
        color: "var(--amber)",
        headline: `Daily-loss kill flag skipped in DEMO (${p.tier ?? "unknown tier"})`,
        detail: typeof p.loss_pct === "number"
          ? `would-be loss ${(p.loss_pct * 100).toFixed(2)}%`
          : "",
      };
    // P.46.G — DailyLossBreaker kill engagement skipped in DEMO.
    case "DAILY_LOSS_KILL_SKIPPED_DEMO":
      return {
        glyph: "·",
        color: "var(--amber)",
        headline: `Daily-loss kill skipped in DEMO (${p.tier ?? "unknown tier"})`,
        detail: typeof p.loss_pct === "number"
          ? `loss ${(p.loss_pct * 100).toFixed(2)}%`
          : "",
      };
    // P.46.G — DrawdownThrottle kill engagement skipped in DEMO.
    // P.46.H — richer payload: peak/current account values + absolute
    // loss in dollars so the operator sees the real numbers.
    case "DRAWDOWN_KILL_SKIPPED_DEMO": {
      const dd = typeof p.current_dd_pct === "number"
        ? `DD ${(p.current_dd_pct * 100).toFixed(1)}%`
        : "";
      const peakAccount = p.peak_account_value as number | undefined;
      const currentAccount = p.current_account_value as number | undefined;
      const lossPct = p.absolute_loss_pct_of_start as number | undefined;
      const detail = (peakAccount !== undefined && currentAccount !== undefined)
        ? `${dd} · peak $${peakAccount.toFixed(0)} → now $${currentAccount.toFixed(0)}${
            lossPct !== undefined ? ` (${lossPct >= 0 ? "+" : ""}${lossPct.toFixed(1)}%)` : ""
          }`
        : dd;
      return {
        glyph: "·",
        color: "var(--amber)",
        headline: "Drawdown kill skipped in DEMO",
        detail,
      };
    }
    // P.46.H — pre-fire warning. Operator sees the buildup before the
    // throttle engages.
    case "DRAWDOWN_THROTTLE_APPROACHING":
      return {
        glyph: "⚠",
        color: "var(--amber)",
        headline: `Drawdown approaching ${(p.next_threshold as number ?? 0) * 100}% threshold`,
        detail: typeof p.current_dd_pct === "number"
          ? `currently ${(p.current_dd_pct * 100).toFixed(1)}%`
          : "",
      };
    // P.46.G — boot-time stuck-state cleanup.
    // P.101 review 12 — damaged saved sleeve values held at 0.
    case "SLEEVE_LOCK_UNUSABLE_ON_REWIRE":
      return {
        glyph: "\u26a0",
        color: "var(--amber)",
        headline: `${strat ?? "(unnamed strategy)"} held at 0% \u2014 its saved sleeve lock is not a usable number`,
        detail: "Set its sleeve with the Strategy Lab slider (a new lock) to end the hold.",
      };
    case "SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE":
      return {
        glyph: "\u26a0",
        color: "var(--amber)",
        headline: `${strat ?? "(unnamed strategy)"} held at 0% \u2014 its saved reallocator cut is not a usable number`,
        // P.101 review 16 — one the reallocator stops sizing returns to its
        // design sleeve at the next relaunch.
        detail: "A weekly reallocation that sizes this strategy re-derives the cut; one that stops sizing it lets it return to its design sleeve at the next relaunch (a LIVE long-only exclusion keeps it at 0%). A drawdown-throttle recovery can also change it.",
      };
    case "DEMO_STUCK_KILL_CLEARED_ON_BOOT": {
      const keys = Array.isArray(p.cleared_keys) ? p.cleared_keys : [];
      return {
        glyph: "🧹",
        color: "var(--text-secondary)",
        headline: "Cleared stuck kill state on boot (DEMO)",
        detail: keys.length ? `keys: ${keys.join(", ")}` : "",
      };
    }
    // P.101 review 15 — an active tier re-applied to rebuilt strategies.
    case "DRAWDOWN_TIER_REAPPLIED": {
      const cuts = p.cuts && typeof p.cuts === "object" ? Object.keys(p.cuts as object).length : 0;
      return {
        glyph: "\u2193",
        color: "var(--amber)",
        // P.101 review 16 — no double space when the level is missing.
        headline: `Drawdown tier ${p.level ? `${p.level as string} ` : ""}re-applied after a restart`,
        detail: cuts ? `${cuts} strateg${cuts === 1 ? "y" : "ies"} cut back to the tier's size` : "",
      };
    }
    // P.46.G — drawdown throttle kill cascade.
    case "DRAWDOWN_KILL":
      return {
        glyph: "🛑",
        color: "var(--neg)",
        headline: typeof p.current_dd_pct === "number"
          ? `Drawdown kill — DD ${(p.current_dd_pct * 100).toFixed(1)}%`
          : "Drawdown kill engaged",
        detail: "",
      };
    case "DRAWDOWN_RECOVERY_OPERATOR_OVERRIDE":
      return {
        glyph: "✓",
        color: "var(--pos)",
        headline: "Drawdown throttle cleared by operator",
        detail: "",
      };
    case "DRAWDOWN_THROTTLE_50PCT":
    case "DRAWDOWN_THROTTLE_25PCT":
      return {
        glyph: "⚠",
        color: "var(--amber)",
        headline: `Drawdown throttle — ${r.action.replace("DRAWDOWN_THROTTLE_", "")} sleeves`,
        detail: typeof p.current_dd_pct === "number"
          ? `DD ${(p.current_dd_pct * 100).toFixed(1)}%`
          : "",
      };
    case "DRAWDOWN_RECOVERY":
      return {
        glyph: "✓",
        color: "var(--pos)",
        headline: "Drawdown throttle recovered — sleeves restored",
        detail: "",
      };
    case "LLM_THESIS_PASS": {
      // P.41.J — fallback "(no direction)" instead of bare "?".
      const dir = (p.direction as string | undefined) ?? "(no direction)";
      const thesis =
        ((p.thesis as string | undefined) ?? "").slice(0, 60) || "thesis fired";
      return {
        glyph: "🧠",
        color: "var(--cyan)",
        headline: `LLM thesis fired — ${sym ?? ""} ${dir}`.trim(),
        detail: thesis,
      };
    }
    case "LLM_THESIS_REJECTED":
      return {
        glyph: "🧠",
        color: "var(--neg)",
        headline: `LLM rejected ${sym ?? ""} — ${reason ?? "parse error"}`.trim(),
        detail: "",
      };
    case "LLM_THESIS_BELOW_THRESHOLD":
      return {
        glyph: "🧠",
        color: "var(--amber)",
        headline: `LLM low-conf ${sym ?? ""} — held back`.trim(),
        detail: typeof conf === "number" ? `conf ${(conf * 100).toFixed(0)}%` : "",
      };
    // P.48 — the unified report scheduler wrote a cadence's HTML file
    // to the operator's Desktop. Show the cadence + where it landed.
    case "REPORT_FILE_WRITTEN": {
      const cadence = (p.cadence as string | undefined) ?? "report";
      const label = (p.period_label as string | undefined) ?? "";
      const path = (p.path as string | undefined) ?? "";
      // Show just the filename (last path segment) to keep it readable.
      const fname = path ? path.split(/[\\/]/).pop() ?? path : "";
      return {
        glyph: "📄",
        color: "var(--cyan)",
        headline: `Report written → ${cadence}${label ? ` ${label}` : ""}`,
        detail: fname,
      };
    }
    // P.83 — a report cadence FAILED to generate. Previously this was
    // log-only and the operator's reports could silently stop.
    case "REPORT_GENERATION_FAILED": {
      const cadence = (p.cadence as string | undefined) ?? "report";
      const label = (p.period_label as string | undefined) ?? "";
      const err = (p.error as string | undefined) ?? "";
      return {
        glyph: "⚠",
        color: "var(--amber)",
        headline: `Report failed → ${cadence}${label ? ` ${label}` : ""}`,
        detail: err.slice(0, 120),
      };
    }
    // P.83 — the operator asked for a regenerate; the scheduler rebuilds
    // the cleared cadences from DB truth within seconds.
    case "REPORT_REGENERATE_REQUESTED": {
      const cadences = (p.cadences as string[] | undefined) ?? [];
      return {
        glyph: "♻",
        color: "var(--cyan)",
        headline: "Reports regenerating",
        detail: cadences.join(", "),
      };
    }
    default:
      // P.78.C4 — an unhandled action rendered as bare lowercased words read
      // like a broken row; label it explicitly as a system event.
      return {
        glyph: "·",
        color: "var(--text-secondary)",
        headline: `System event: ${titleCaseAction(r.action)}`,
        detail: [strat, sym, reason].filter(Boolean).join(" · "),
      };
  }
}
