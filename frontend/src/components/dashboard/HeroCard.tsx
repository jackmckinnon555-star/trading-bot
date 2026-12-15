/**
 * HeroCard (P.77.C1, P.99) — the FIRST thing on the dashboard: a plain-English
 * "am I making money and is the bot OK?" answer.
 *
 * Three lines, no jargon:
 *   1. "This system is up/down $X today", with its total since the P/L
 *      baseline beside it — or the same for the whole broker account when
 *      Settings → Header P/L is set to the whole account.
 *   2. "Bot is OK" / "Bot needs attention: <plain reason>" — from the
 *      health summary (overall + idle_reason/idle_detail, already
 *      plain-English per P.63.B).
 *   3. One context sentence in the WhyIdlePanel/DailySummaryCard voice.
 *
 * P.99 — follows the same scope switch as the header, the tab title and the
 * instrument view, so they always describe the same book. The old fallback
 * that showed the bot's own result under a whole-account "today" is gone, and
 * an unknown figure reads "—" with the reason, never $0.
 */
import type { ReactNode } from "react";

import { useHeadlinePnl } from "../../lib/hooks/useHeadlinePnl";
import { useHealthSummary } from "../../lib/hooks/useHealthSummary";
import { usePnlScope } from "../../lib/hooks/usePnlScope";
import {
  describeSystemToday,
  describeSystemTotal,
  useSystemPnl,
} from "../../lib/hooks/useSystemPnl";
import { fmtMoney, signClass } from "../../lib/format";
import { explainHealth } from "../../lib/healthReasons";

export function HeroCard() {
  const [scope] = usePnlScope();
  const system = useSystemPnl();
  const account = useHeadlinePnl();
  const { data: health } = useHealthSummary();
  const isSystem = scope === "system";

  // ── line 1: the money answer ──
  const subject = isSystem ? "This system" : "The whole account";
  const todayValue: number | null = isSystem
    ? system.today
    : account.accountLive
      ? account.today
      : null;
  const stale = isSystem ? system.stale : account.stale;
  const moneyTitle = isSystem
    ? describeSystemToday(system)
    : !account.accountLive
      ? "No broker account is connected, so the whole account's result today isn't known."
      : account.stale
        ? `Broker reconnecting — showing the last known numbers${
            account.asOfLabel ? ` from ${account.asOfLabel}` : ""
          }.`
        : "The whole broker account's move today, including anything else on the account.";

  let money: ReactNode;
  if (isSystem && system.loading) {
    money = <>Checking this system&apos;s P&amp;L…</>;
  } else if (todayValue === null) {
    money = <>{subject} today: —</>;
  } else if (Math.abs(todayValue) < 0.005) {
    money = <>{subject} is flat today</>;
  } else {
    money = (
      <>
        {subject} is {todayValue > 0 ? "up" : "down"}{" "}
        <span className={signClass(todayValue)}>
          {fmtMoney(Math.abs(todayValue)).replace(/^[+-]/, "")}
        </span>{" "}
        today
      </>
    );
  }

  const total: number | null = isSystem
    ? system.total
    : account.accountLive
      ? account.total
      : null;
  const totalLabel = isSystem
    ? system.sinceLabel
      ? `This system since ${system.sinceLabel}`
      : "This system, all time"
    : "Whole account total";

  // ── line 2: the bot-health answer ──
  const overall = health?.overall ?? null;
  const botOk = overall === "green";
  const idleDetail = health?.idle_detail ?? null;
  const brokerNote =
    (health as { broker_note?: string | null } | undefined)?.broker_note ??
    null;
  // P.106 — the old fallback here read "running with a warning — check the
  // SYSTEM badge", which sent the operator hunting for a reason the backend
  // had already written down. `explainHealth` reads that text (wiring
  // reasons, the redirected-state note, kill/idle/broker prose) and
  // translates the remaining machine codes, so the card NAMES the problem.
  const explanations = explainHealth(health);
  const top = explanations[0];
  const attentionReason =
    top?.short ??
    health?.kill_reason_decoded ??
    idleDetail ??
    brokerNote ??
    null;

  // ── line 3: one context sentence ──
  const strategies = health?.strategies_armed ?? null;
  const context = !health
    ? "Connecting to the bot…"
    : health.idle_reason
      ? (idleDetail ?? "The bot isn't trading right now.")
      : strategies != null
        ? `${strategies} strategies are watching the market and will trade when their rules line up.`
        : "The bot is watching the market.";

  const dotColor = botOk
    ? "var(--pos, #2ecc71)"
    : overall === "red"
      ? "var(--neg, #ff5c5c)"
      : "var(--amber, #f5a623)";

  return (
    <div
      data-testid="hero-card"
      data-tour="hero-card"
      style={{
        background: "var(--bg-panel)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-md, 8px)",
        padding: "var(--sp-3)",
        display: "flex",
        flexWrap: "wrap",
        alignItems: "center",
        gap: "var(--sp-3)",
        justifyContent: "space-between",
      }}
    >
      {/* money answer */}
      <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
        <span
          data-testid="hero-money"
          style={{
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-xl)",
            fontWeight: 700,
            lineHeight: 1.1,
            opacity: stale ? 0.6 : 1,
          }}
          title={moneyTitle}
        >
          {money}
        </span>
        <span
          data-testid="hero-total"
          title={isSystem ? describeSystemTotal(system) : undefined}
          style={{
            fontSize: "var(--fs-xs)",
            color: "var(--text-tertiary)",
          }}
        >
          {totalLabel}:{" "}
          <span className={`num ${total === null ? "" : signClass(total)}`}>
            {total === null ? "—" : fmtMoney(total)}
          </span>
          {!isSystem && account.sharedKey ? (
            <span style={{ opacity: 0.8 }}>
              {" "}
              (shared key, includes other installs)
            </span>
          ) : null}
          {stale ? (
            <span style={{ color: "var(--amber)" }}> · reconnecting…</span>
          ) : null}
        </span>
      </div>

      {/* bot-health answer + context */}
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: 2,
          minWidth: 0,
          maxWidth: 520,
        }}
      >
        <span
          data-testid="hero-health"
          style={{
            display: "inline-flex",
            alignItems: "center",
            flexWrap: "wrap",
            gap: 8,
            fontWeight: 600,
            fontSize: "var(--fs-sm)",
          }}
        >
          <span
            aria-hidden
            style={{
              width: 9,
              height: 9,
              borderRadius: "50%",
              background: dotColor,
              display: "inline-block",
              flexShrink: 0,
            }}
          />
          <span title={top?.text}>
            {overall == null
              ? "Checking the bot…"
              : botOk
                ? "Bot is OK"
                : `Bot needs attention${
                    attentionReason ? `: ${attentionReason}` : ""
                  }`}
          </span>
          {/* P.106 — the one click that fixes it, where we know the route. */}
          {!botOk && top?.fix ? (
            <button
              type="button"
              data-testid="hero-health-fix"
              onClick={() => {
                // P.107 — this used to fire the drawer event and then a
                // 120 ms setTimeout for the focus event. AppFrame already
                // accepts `{drawer, focusField}` and re-broadcasts the
                // focus itself, so the timer bought nothing and could fire
                // after unmount (the vitest run surfaced it as a
                // "window is not defined" uncaught exception once the test
                // environment had been torn down). One event, no timer.
                window.dispatchEvent(
                  new CustomEvent("tra:open-drawer", {
                    detail: {
                      drawer: top.fix?.drawer,
                      focusField: top.fix?.field,
                    },
                  }),
                );
              }}
              style={{
                background: "transparent",
                border: "1px solid var(--cyan)",
                borderRadius: "var(--r-sm)",
                color: "var(--cyan)",
                fontFamily: "var(--font-mono)",
                fontSize: "var(--fs-xs)",
                padding: "1px 8px",
                cursor: "pointer",
                flexShrink: 0,
              }}
            >
              {top.fix.label}
            </button>
          ) : null}
          {explanations.length > 1 ? (
            <span
              data-testid="hero-health-more"
              title={explanations
                .slice(1)
                .map((e) => e.short)
                .join("\n")}
              style={{
                color: "var(--text-tertiary)",
                fontWeight: 400,
                fontSize: "var(--fs-xs)",
                flexShrink: 0,
              }}
            >
              +{explanations.length - 1} more
            </span>
          ) : null}
        </span>
        <span
          data-testid="hero-context"
          style={{
            fontSize: "var(--fs-xs)",
            color: "var(--text-secondary)",
          }}
        >
          {context}
        </span>
      </div>
    </div>
  );
}
