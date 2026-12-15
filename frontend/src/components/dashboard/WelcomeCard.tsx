/**
 * WelcomeCard — dismissible 3-step quick-start at the top of the
 * Dashboard. First-run only; once dismissed it stays hidden via
 * localStorage.
 *
 * Steps adapt to current state:
 *   1. Demo running     ✓ if we see ANY audit row, else ·
 *   2. Connect Alpaca   ✓ if a real Alpaca creds are set, else opens Settings
 *   3. Enable a strategy  ✓ if any non-demo strategy is enabled
 *
 * No backend support needed — purely client-side first-run UX.
 */
import { useState } from "react";
import { Pill } from "../primitives";
import { useStrategies } from "../../lib/hooks/useStrategies";
import { useCredentials } from "../../lib/hooks/useSettings";
import { useAuditRecent } from "../../lib/hooks/useAudit";
import { useMode } from "../../lib/hooks/useMode";
import { EnableStrategyConfirm } from "./EnableStrategyConfirm";
import {
  LITERATURE_SHARPE_LABEL,
  STRATEGY_CATALOG,
  literatureSharpeText,
  type StrategyCitation,
} from "../../lib/strategy_catalog";

const DISMISS_KEY = "tra.welcome_dismissed_v1";
const ALL_DONE_KEY = "tra.welcome_all_done_at";
// P.38 — auto-dismiss the welcome card 24h after allDone first turns
// true. The operator's already done the three steps, so the card
// becomes noise; auto-hide is gentler than persistent dismissal.
const AUTO_DISMISS_AFTER_MS = 24 * 60 * 60 * 1000;

export interface WelcomeCardProps {
  onOpenSettings: () => void;
}

/**
 * P.98 (C9) — the parenthetical after "… is the recommended starter",
 * DERIVED from the starter's catalog entry instead of typed into this card.
 *
 * The card used to print a literature Sharpe range here that no paper in the
 * entry's own references supports (the catalog carries 0/0 for it), right
 * above the button that arms the strategy. A figure now appears only when
 * `literatureSharpeText` can source one, and then under the shared
 * LITERATURE_SHARPE_LABEL; otherwise only the entry's crowding tier shows.
 * Returns "" when there is no catalog entry at all. Exported for tests.
 */
export function recommendedStarterNote(
  cat:
    | Pick<StrategyCitation, "sharpeLow" | "sharpeHigh" | "crowding">
    | null
    | undefined,
): string {
  if (!cat) return "";
  const sharpe = literatureSharpeText(cat);
  const parts = [
    sharpe ? `${LITERATURE_SHARPE_LABEL} ${sharpe}` : null,
    `${cat.crowding.toLowerCase()} crowding risk`,
  ].filter((part): part is string => part !== null);
  return ` (${parts.join(", ")})`;
}

export function WelcomeCard({ onOpenSettings }: WelcomeCardProps) {
  const [dismissed, setDismissed] = useState<boolean>(() => {
    try {
      return localStorage.getItem(DISMISS_KEY) === "1";
    } catch {
      return false;
    }
  });
  const [enableTarget, setEnableTarget] = useState<{ id: string; gated: boolean } | null>(null);
  const audit = useAuditRecent({ limit: 5 });
  const creds = useCredentials();
  const strategies = useStrategies();
  const mode = useMode();

  if (dismissed) return null;

  const demoRunning = (audit.data?.items ?? []).some(
    (i) =>
      i.action.startsWith("STRATEGY_") || i.action === "ENGINE_START",
  );
  // P.41.G G6 — distinguish "audit still loading / first trade hasn't
  // landed yet" from "definitely not running". The 5s grace prevents
  // step 1 from flickering between a "1" placeholder and ✓ during the
  // brief window between dashboard load and the first synthetic emit.
  const isAwaitingFirstTrade =
    !demoRunning &&
    mode.data?.current === "DEMO" &&
    !audit.error &&
    (audit.isLoading || (audit.data?.items ?? []).length === 0);
  const alpacaConnected = (creds.data?.credentials ?? []).some(
    (c) => c.name === "alpaca_key" && c.is_set,
  );
  const enabledNonDemo = (strategies.data?.strategies ?? []).filter(
    (s) =>
      s.enabled &&
      s.id !== "MOMENTUM_DEMO" &&
      s.id !== "HELLO_WORLD",
  );
  const anyRealEnabled = enabledNonDemo.length > 0;
  const allDone = demoRunning && alpacaConnected && anyRealEnabled;

  // P.38 — when allDone first becomes true, stamp the timestamp.
  // 24h later, auto-dismiss permanently.
  if (allDone) {
    try {
      let firstDoneAt = Number(localStorage.getItem(ALL_DONE_KEY) || 0);
      if (!firstDoneAt) {
        firstDoneAt = Date.now();
        localStorage.setItem(ALL_DONE_KEY, String(firstDoneAt));
      }
      if (Date.now() - firstDoneAt > AUTO_DISMISS_AFTER_MS) {
        localStorage.setItem(DISMISS_KEY, "1");
        return null;
      }
    } catch {
      /* ignore */
    }
  }

  const dismiss = () => {
    try {
      localStorage.setItem(DISMISS_KEY, "1");
    } catch {
      /* private mode: just hide for this session */
    }
    setDismissed(true);
  };

  const recommendedStarter = STRATEGY_CATALOG.find(
    (s) => s.id === "CALENDAR_SEASONALITY",
  );
  const isStarterGated = (strategies.data?.strategies ?? []).some(
    (s) =>
      s.id === "CALENDAR_SEASONALITY" &&
      !s.enabled &&
      (s.last_error ?? "").startsWith("promotion_gate"),
  );

  return (
    <>
    <EnableStrategyConfirm
      strategyId={enableTarget?.id ?? null}
      isGated={enableTarget?.gated}
      onClose={() => setEnableTarget(null)}
      onSuccess={() => strategies.refetch()}
    />
    <div
      role="region"
      aria-label="welcome quick-start"
      style={{
        background: "linear-gradient(135deg, rgba(74,158,255,0.06), rgba(46,204,113,0.04))",
        border: "1px solid var(--border-default)",
        borderLeft: "3px solid var(--cyan)",
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-3) var(--sp-4)",
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-2)",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
        }}
      >
        <div style={{ display: "flex", alignItems: "baseline", gap: "var(--sp-2)" }}>
          <span
            style={{
              fontSize: "var(--fs-sm)",
              letterSpacing: "0.12em",
              textTransform: "uppercase",
              fontWeight: 700,
              color: "var(--cyan)",
            }}
          >
            👋 Welcome to TRA Trading
          </span>
          {allDone ? <Pill variant="ok" dot>READY</Pill> : null}
        </div>
        <button
          type="button"
          onClick={dismiss}
          style={{
            background: "transparent",
            border: "none",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            cursor: "pointer",
            padding: 0,
          }}
          aria-label="Dismiss welcome card"
        >
          {allDone ? "✓ Done — dismiss" : "dismiss"}
        </button>
      </div>

      <p
        style={{
          margin: 0,
          color: "var(--text-secondary)",
          fontSize: "var(--fs-xs)",
          lineHeight: "var(--lh-relaxed)",
        }}
      >
        Self-running algorithmic day-trading bot. Boots in DEMO on a
        real-time market-data feed (no real money). Above this card, the
        Quick Rundown shows your live snapshot — P&L on the left,
        candlesticks of what the bot is trading on the right. Three
        steps to graduate from "watching the demo" to "trading real
        edge":
      </p>

      <ol
        style={{
          margin: 0,
          paddingLeft: 0,
          listStyle: "none",
          display: "flex",
          flexDirection: "column",
          gap: 6,
        }}
      >
        <Step
          done={demoRunning}
          pending={isAwaitingFirstTrade}
          number={1}
          title="Demo bot is trading"
          body={
            demoRunning
              ? "Real-market trades firing every ~30s. Watch the Quick Rundown's candle charts populate."
              : isAwaitingFirstTrade
              ? "Waiting for first trade… orchestrator boots within ~30s of launch."
              : "Engine starting — first trade fires within ~30 seconds. No action required."
          }
        />
        <Step
          done={alpacaConnected}
          number={2}
          title="Connect your own Alpaca key (optional)"
          body={
            alpacaConnected
              ? "Your Alpaca key is stored in your OS keychain. Switch the mode pill (top left) from DEMO → PAPER to start trading your own paper account."
              : "PAPER already works out of the box via a built-in shared paper key. To trade your OWN paper account — and for LIVE, which requires it — open Settings (⚙) → paste your own Alpaca key + secret (free at alpaca.markets)."
          }
          actionLabel={alpacaConnected ? null : "Open Settings"}
          onAction={alpacaConnected ? undefined : onOpenSettings}
        />
        <Step
          done={anyRealEnabled}
          number={3}
          title="Enable a cited strategy"
          body={
            anyRealEnabled
              ? `${enabledNonDemo.length} cited strateg${enabledNonDemo.length === 1 ? "y" : "ies"} running. Watch the EQUITY CURVE for live results.`
              : // P.98 (C9) — the note is derived from the catalog entry: a
                // literature figure shows only when the entry can source one.
                `Calendar Seasonality is the recommended starter${recommendedStarterNote(recommendedStarter)}. Override the 30-day paper-history gate to enable it now.`
          }
          actionLabel={
            anyRealEnabled
              ? null
              : recommendedStarter
              ? "Enable Calendar Seasonality"
              : null
          }
          onAction={
            anyRealEnabled || !recommendedStarter
              ? undefined
              : () =>
                  setEnableTarget({
                    id: recommendedStarter.id,
                    gated: isStarterGated,
                  })
          }
        />
      </ol>

      {/* P.30 — Learn drawer CTA. Operator-facing primer for newcomers. */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          padding: "8px 10px",
          marginTop: 4,
          border: "1px solid var(--border-subtle)",
          borderRadius: "var(--r-sm)",
          background: "var(--bg-app)",
        }}
      >
        <span
          style={{
            fontSize: "var(--fs-xs)",
            color: "var(--text-secondary)",
            lineHeight: 1.5,
          }}
        >
          📚 New here? Open the <strong>Learn</strong> drawer for a 30-min
          curriculum on day-trading, strategies, and how this app works.
        </span>
        <button
          type="button"
          onClick={() =>
            window.dispatchEvent(
              new CustomEvent("tra:open-drawer", { detail: "learn" }),
            )
          }
          style={{
            background: "transparent",
            border: "1px solid var(--border-subtle)",
            color: "var(--text-primary)",
            fontFamily: "var(--font-mono)",
            fontSize: "11px",
            padding: "4px 10px",
            cursor: "pointer",
            borderRadius: "var(--r-sm)",
            whiteSpace: "nowrap",
          }}
        >
          Open Learn (Ctrl+Shift+E)
        </button>
      </div>
    </div>
    </>
  );
}

function Step({
  done,
  pending = false,
  number,
  title,
  body,
  actionLabel,
  onAction,
}: {
  done: boolean;
  pending?: boolean;
  number: number;
  title: string;
  body: string;
  actionLabel?: string | null;
  onAction?: () => void;
}) {
  return (
    <li
      style={{
        display: "grid",
        gridTemplateColumns: "24px 1fr auto",
        gap: "var(--sp-2)",
        alignItems: "baseline",
        padding: "4px 0",
      }}
    >
      <span
        aria-hidden
        style={{
          color: done
            ? "var(--pos)"
            : pending
            ? "var(--cyan)"
            : "var(--text-tertiary)",
          fontSize: "var(--fs-sm)",
          fontWeight: 700,
          textAlign: "center",
        }}
      >
        {done ? "✓" : pending ? "…" : number}
      </span>
      <div>
        <div
          style={{
            color: "var(--text-primary)",
            fontSize: "var(--fs-sm)",
            fontWeight: 600,
          }}
        >
          {title}
        </div>
        <div
          style={{
            color: "var(--text-secondary)",
            fontSize: "var(--fs-xs)",
            lineHeight: 1.5,
          }}
        >
          {body}
        </div>
      </div>
      {actionLabel && onAction ? (
        <button
          type="button"
          onClick={onAction}
          style={{
            padding: "4px 10px",
            background: "var(--cyan)",
            color: "var(--bg-app)",
            border: "1px solid var(--cyan)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.08em",
            fontWeight: 700,
            fontFamily: "var(--font-mono)",
            borderRadius: "var(--r-sm)",
            cursor: "pointer",
            textTransform: "uppercase",
            whiteSpace: "nowrap",
          }}
        >
          {actionLabel}
        </button>
      ) : null}
    </li>
  );
}
