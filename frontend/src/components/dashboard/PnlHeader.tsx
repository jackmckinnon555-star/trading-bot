/**
 * PnlHeader — the big tabular P&L number in the header.
 *
 * P.98 H — two scopes, chosen in Settings → Header P/L (usePnlScope):
 *   "system"  (default) — SystemPnlHeader: THIS app's own P&L, one bar per
 *             trading day, and this system's result today.
 *   "account" — AccountPnlHeader below: the whole-account view exactly as it
 *             was before, pinned by PnlHeader.account-parity.test.tsx.
 *
 * P.56 — operator chose "Both": the headline is the TOTAL account P&L
 * (account equity − baseline, read straight from the broker), with
 * today's P&L (equity − last close) as a secondary stat. This is real
 * and never blank — the old version reconstructed only today's closed
 * trades and showed $0 with no graph whenever trades were missing P&L
 * or the day had rolled over. The sparkline is the real account-equity
 * curve. Falls back to today's KPI combined when no broker is wired.
 */
import { useMemo } from "react";
import { useHeadlinePnl } from "../../lib/hooks/useHeadlinePnl";
import { useEquityCurve } from "../../lib/hooks/useEquityCurve";
import { usePnlScope } from "../../lib/hooks/usePnlScope";
import { fmtMoney, signClass } from "../../lib/format";
import { Sparkline } from "../primitives";
import { SystemPnlHeader } from "./SystemPnlHeader";

export function PnlHeader() {
  const [scope] = usePnlScope();
  return scope === "account" ? <AccountPnlHeader /> : <SystemPnlHeader />;
}

/** The whole-account header, unchanged from before P.98 H. */
export function AccountPnlHeader() {
  // P.77.C1 — the headline numbers come from the SHARED useHeadlinePnl
  // hook (also consumed by the dashboard HeroCard), so the header and the
  // hero can never disagree. All precedence/stale logic lives there.
  const {
    total,
    today,
    botToday,
    baselineToday,
    baselineTotal,
    hasBaseline,
    baselineSinceLabel,
    accountLive,
    stale,
    asOfLabel,
    trades,
    ownOpenPositions,
    accountOpenPositions,
    sharedKey,
  } = useHeadlinePnl();
  // P.56 — the real account-equity curve (never blank after the close
  // / on NULL-pnl trades, unlike the today-only trade reconstruction).
  const { data: equityCurve } = useEquityCurve("all", "account");
  const sparkSeries = useMemo<number[]>(
    () => (equityCurve ?? []).map((p) => p.bot),
    [equityCurve],
  );
  const sparkTone: "pos" | "neg" | "neutral" =
    total > 0 ? "pos" : total < 0 ? "neg" : "neutral";
  const lineStyle = {
    fontSize: "var(--fs-xs)",
    color: "var(--text-tertiary)",
    letterSpacing: "0.08em",
    textTransform: "uppercase",
  } as const;

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        alignItems: "flex-end",
        gap: 0,
      }}
    >
      <span
        className={`num ${signClass(total)}`}
        // P.75 (B4) — when the broker read is stale (a DNS/network blip), the
        // big number is a frozen last-known value, not live. Dim it + mark it
        // so a frozen figure can't read as a live one during the operator's
        // frequent reconnect blips. The "· reconnecting…" secondary line below
        // carries the full explanation.
        title={
          stale
            ? `Last-known account equity${
                asOfLabel ? ` from ${asOfLabel}` : ""
              } — broker reconnecting. Not live.`
            : // P.96 — the reset function existed since P.65 but nothing
              // pointed at it; the operator asked for "a function to
              // remove that" not knowing it was already there.
              "Total account P&L since your last reset. Wipe it and start " +
              "from scratch anytime: press Ctrl+K and run “Reset total " +
              "P/L”, or use the ⚙ drawer's Reset total P/L panel."
        }
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-2xl)",
          fontWeight: 700,
          letterSpacing: "-0.01em",
          lineHeight: 1.05,
          opacity: stale ? 0.5 : 1,
        }}
      >
        {fmtMoney(total)}
      </span>
      {sparkSeries.length > 1 ? (
        <Sparkline
          data={sparkSeries}
          width={84}
          height={16}
          tone={sparkTone}
          ariaLabel="Account equity progression"
        />
      ) : null}
      {/* P.96 D — the operator's chosen order: THIS BOT's own result
          leads the daily lines; the whole-account figure stays visible
          but clearly secondary. `botToday` now counts ONLY positions in
          this install's book (pro-rated on shared symbols, session-delta
          for today) — it previously summed every position on the shared
          account, so a line labelled "Bot" carried other installs'
          money. */}
      {accountLive ? (
        <span
          title={`THIS bot's own P&L today: realized from its trades closed today + today's move on its own open positions (${ownOpenPositions} open). Positions other installs hold on the shared account are excluded.`}
          style={lineStyle}
        >
          Bot ·{" "}
          <span className={signClass(botToday)}>{fmtMoney(botToday)} today</span>
        </span>
      ) : null}
      <span
        style={{
          fontSize: "var(--fs-xs)",
          color: "var(--text-tertiary)",
          letterSpacing: "0.08em",
          textTransform: "uppercase",
          opacity: accountLive && !stale ? 0.75 : 1,
        }}
      >
        {accountLive ? (
          stale ? (
            // P.74 — broker read failed; show last-known + reconnecting instead
            // of a misleading "$0 today" (the account delta isn't computable
            // offline). The Bot/Validation lines stay accurate (DB-sourced).
            <span
              title={`Broker temporarily unreachable (network blip). Showing the last-known account equity${
                asOfLabel ? ` from ${asOfLabel}` : ""
              }. Reconnecting automatically — your Bot/Validation P&L is live from the database.`}
              style={{ color: "var(--amber)" }}
            >
              Account · last known{asOfLabel ? ` ${asOfLabel}` : ""} ·
              reconnecting…
            </span>
          ) : (
            <span
              title={`The WHOLE account's move today (${accountOpenPositions} position${
                accountOpenPositions === 1 ? "" : "s"
              } account-wide).${
                sharedKey
                  ? " You are on the shared built-in paper key: other installs' trades move this figure — it is NOT your bot's performance. Add your own Alpaca paper key in Settings → Credentials to end that."
                  : ""
              }`}
            >
              Account ·{" "}
              <span className={signClass(today)}>{fmtMoney(today)} today</span>
              {sharedKey ? <span style={{ opacity: 0.7 }}> (shared)</span> : null}
            </span>
          )
        ) : (
          <>
            P&L Today · {trades} trade{trades === 1 ? "" : "s"}
          </>
        )}
      </span>
      {/* P.71 / P.76 — the VIRTUAL validation (shadow) book, at $0 real risk.
          Every strategy shadow-trades it regardless of its lock status; it's
          the realized record the conviction gate reads to unlock/lock. Surfaced
          separately so the header P/L isn't blind to it. */}
      {accountLive && hasBaseline ? (
        <span
          title={`Validation book (VIRTUAL — $0 real risk): realized P&L from the shadow-book strategies closed today. Lifetime${
            baselineSinceLabel ? ` since ${baselineSinceLabel} (the real-price cutover — earlier synthetic-price rows are excluded)` : ""
          }: ${fmtMoney(
            baselineTotal,
          )}. Every strategy shadow-trades this book — it's the record the conviction gate uses to mark a strategy PROVEN or LOCKED — separate from your paper account.`}
          style={lineStyle}
        >
          Validation ·{" "}
          <span className={signClass(baselineToday)}>
            {fmtMoney(baselineToday)} today
          </span>{" "}
          <span style={{ opacity: 0.7 }}>
            (virtual{baselineSinceLabel ? ` · since ${baselineSinceLabel}` : ""})
          </span>
        </span>
      ) : null}
      {/* P.96 D — the P.71 "Combined" line is GONE from the header: it
          added real money to VIRTUAL validation-book money in one figure
          — a category error the operator's "only per-system" request
          removes. The API field remains for compatibility. */}
    </div>
  );
}
