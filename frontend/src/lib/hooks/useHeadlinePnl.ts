/**
 * useHeadlinePnl (P.77.C1) — the ONE place that decides what the
 * headline P&L numbers are.
 *
 * Extracted from PnlHeader so every "Whole account" headline (the header,
 * the hero card, the instrument view) reads the exact same precedence and
 * can never drift. P.99 — in the default "This system" scope those surfaces
 * read useSystemPnl instead; the validation-book line reads here in both:
 *   - total  = broker-account total (equity − baseline) when the account
 *              is live, else today's KPI realized+unrealized fallback.
 *   - today  = account-equity delta vs prior close (whole-account).
 *   - botToday / baseline / combined — the P.65/P.71 secondary lines.
 *   - stale / asOfLabel — the P.74 "last known · reconnecting" state.
 */
import { useMemo } from "react";
import { useAccount } from "./useAccount";
import { useKpis } from "./useKpis";

export interface HeadlinePnl {
  /** The big number: account total P&L (or KPI fallback when no broker). */
  total: number;
  /** Whole-account P&L today (equity − prior close). */
  today: number;
  /** The bot's own result today (realized + unrealized on real capital). */
  botToday: number;
  /** VIRTUAL validation-book realized today / lifetime (P.71). */
  baselineToday: number;
  baselineTotal: number;
  /** real bot + virtual validation, honestly labeled. */
  combinedToday: number;
  hasBaseline: boolean;
  /** P.90 C12 — short local date of the real-price cutover the validation
   *  book's lifetime figure counts from (e.g. "Jul 8"), else null. */
  baselineSinceLabel: string | null;
  /** true when the broker account read succeeded (live headline). */
  accountLive: boolean;
  /** P.74 — broker read failed this poll; `total` is last-known. */
  stale: boolean;
  /** "HH:MM" of the last-known equity when stale, else null. */
  asOfLabel: string | null;
  /** KPI trade count (the no-broker fallback line). */
  trades: number;
  /** P.96 D — OPEN rows in THIS install's own book (vs whole-account). */
  ownOpenPositions: number;
  accountOpenPositions: number;
  /** P.96 D — true on the shared built-in paper key: other installs'
   *  trades move the account equity (the source of the residual). */
  sharedKey: boolean;
}

export function useHeadlinePnl(): HeadlinePnl {
  const { data: account } = useAccount();
  const { data: kpis } = useKpis("today");

  const accountLive = account?.available === true;
  const total = accountLive
    ? account!.total_pnl
    : (kpis?.realized_pnl ?? 0) + (kpis?.unrealized_pnl ?? 0);
  const today = account?.today_pnl ?? 0;
  const stale = accountLive && account?.stale === true;
  const asOfLabel = useMemo<string | null>(() => {
    if (!account?.equity_as_of) return null;
    const d = new Date(account.equity_as_of);
    if (Number.isNaN(d.getTime())) return null;
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }, [account?.equity_as_of]);
  const botToday = account?.bot_today ?? 0;
  const baselineToday = account?.baseline_realized_today ?? 0;
  const baselineTotal = account?.baseline_realized_total ?? 0;
  const combinedToday = account?.combined_today ?? botToday + baselineToday;
  const hasBaseline =
    account?.baseline_realized_today != null ||
    account?.baseline_realized_total != null;
  // P.90 C12 — the validation book only counts real-price rows (post the
  // P.73 cutover); label the lifetime figure "since <date>" so it never
  // reads as an all-time record. Tolerant of a bare-naive ISO (treated as
  // UTC, the backend storage convention).
  const baselineSinceLabel = useMemo<string | null>(() => {
    const raw = account?.baseline_since;
    if (!raw) return null;
    const iso = /Z|[+-]\d{2}:?\d{2}$/.test(raw) ? raw : `${raw}Z`;
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return null;
    return d.toLocaleDateString([], { month: "short", day: "numeric" });
  }, [account?.baseline_since]);
  const trades = kpis?.trades ?? 0;

  return {
    total,
    today,
    botToday,
    baselineToday,
    baselineTotal,
    combinedToday,
    hasBaseline,
    baselineSinceLabel,
    accountLive,
    stale,
    asOfLabel,
    trades,
    ownOpenPositions: account?.own_open_positions ?? 0,
    accountOpenPositions: account?.open_positions ?? 0,
    sharedKey: account?.shared_key === true,
  };
}
