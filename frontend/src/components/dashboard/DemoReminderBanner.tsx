/**
 * DemoReminderBanner (P.24, gap U11) — periodic reminder while running
 * in DEMO that the displayed P&L is virtual.
 *
 * Visibility logic:
 *   - Only renders when current mode === "DEMO".
 *   - On mount: if no mute timestamp in localStorage OR the mute is
 *     older than 30 min, show. Otherwise hide.
 *   - "Dismiss" sets the mute timestamp to now; the banner stays hidden
 *     for ~30 minutes.
 *   - A periodic interval re-checks every 60s so a session left open
 *     for hours sees the reminder roughly every half hour.
 *
 * Deliberately small + non-intrusive — a thin row above the welcome
 * card, not a modal.
 */
import { useEffect, useState } from "react";
import { useMode } from "../../lib/hooks/useMode";
import { useStrategies } from "../../lib/hooks/useStrategies";
import { useHealth } from "../../lib/hooks/useHealth";
import { fireMilestone } from "../../lib/milestones";

const MUTE_KEY = "tra:demo-reminder-muted-until";
const FIRST_SEEN_KEY = "tra:demo-first-seen";
const MUTE_MS = 30 * 60 * 1000; // 30 minutes
// P.33 — after 7 days in DEMO, the banner copy escalates from
// informational to "ready to upgrade?" since most operators evaluating
// the trial decide within a week.
const ESCALATE_AFTER_MS = 7 * 24 * 60 * 60 * 1000;

function readMutedUntil(): number {
  try {
    const raw = localStorage.getItem(MUTE_KEY);
    if (!raw) return 0;
    const n = Number(raw);
    return Number.isFinite(n) ? n : 0;
  } catch {
    return 0;
  }
}

function readFirstSeen(): number {
  try {
    const raw = localStorage.getItem(FIRST_SEEN_KEY);
    if (raw) {
      const n = Number(raw);
      if (Number.isFinite(n) && n > 0) return n;
    }
    const now = Date.now();
    localStorage.setItem(FIRST_SEEN_KEY, String(now));
    return now;
  } catch {
    return Date.now();
  }
}

export function DemoReminderBanner() {
  const { data: mode } = useMode();
  const { data: strategies } = useStrategies();
  const { data: health } = useHealth();
  const [tick, setTick] = useState(0);

  // Re-evaluate visibility every 60s. Cheap; no network call.
  useEffect(() => {
    const id = setInterval(() => setTick((v) => v + 1), 60_000);
    return () => clearInterval(id);
  }, []);

  // P.41.F F7 — fire the "ready for a real strategy?" milestone 30s
  // after first DEMO entry, but only when the operator has NOT yet
  // hand-enabled a cited strategy. The fireMilestone() helper is
  // idempotent + localStorage-gated, so this is safe to call on every
  // re-render once the criteria are met.
  useEffect(() => {
    if (mode?.current !== "DEMO") return;
    const list = strategies?.strategies ?? [];
    // The MOMENTUM_DEMO heartbeat is always-enabled in DEMO; HELLO_WORLD
    // is a smoke-test stub. Both don't count as "real" strategies.
    const enabledReal = list.filter(
      (s) =>
        s.enabled &&
        s.id !== "MOMENTUM_DEMO" &&
        s.id !== "HELLO_WORLD",
    );
    if (enabledReal.length > 0) return;
    const firstSeen = readFirstSeen();
    const elapsedMs = Date.now() - firstSeen;
    if (elapsedMs < 30_000) {
      const remaining = 30_000 - elapsedMs + 250;
      const t = window.setTimeout(
        () => fireMilestone("demo-30s-suggest-strategy"),
        remaining,
      );
      return () => window.clearTimeout(t);
    }
    // Already > 30s — fire immediately (idempotent if already seen).
    fireMilestone("demo-30s-suggest-strategy");
  }, [mode?.current, strategies]);

  if (mode?.current !== "DEMO") return null;
  const mutedUntil = readMutedUntil();
  if (Date.now() < mutedUntil) return null;
  // tick is referenced so the lint pass + React re-render correctly when
  // the mute window expires while the banner is mounted.
  void tick;

  const firstSeen = readFirstSeen();
  const isLongStayer = Date.now() - firstSeen > ESCALATE_AFTER_MS;

  const dismiss = () => {
    try {
      localStorage.setItem(MUTE_KEY, String(Date.now() + MUTE_MS));
    } catch {
      /* ignore */
    }
    setTick((v) => v + 1);
  };

  const openSettings = () =>
    // P.41.G G9 — pre-focus the alpaca_key field so the operator
    // doesn't have to scroll the Settings drawer to find it.
    window.dispatchEvent(
      new CustomEvent("tra:open-drawer", {
        detail: { drawer: "settings", focusField: "alpaca_key" },
      }),
    );

  return (
    <div
      role="status"
      style={{
        display: "flex",
        alignItems: "center",
        gap: "var(--sp-3)",
        padding: "8px 14px",
        background: "rgba(231,167,33,0.10)",
        border: "1px solid var(--amber)",
        borderLeftWidth: 3,
        borderRadius: "var(--r-sm)",
        fontSize: "var(--fs-xs)",
        color: "var(--text-secondary)",
        fontFamily: "var(--font-mono)",
      }}
    >
      <span
        style={{
          color: "var(--amber)",
          fontWeight: 700,
          letterSpacing: "0.10em",
          textTransform: "uppercase",
        }}
      >
        {isLongStayer ? "READY TO UPGRADE?" : "DEMO MODE"}
      </span>
      <span style={{ flex: 1 }}>
        {isLongStayer
          ? "You've been in DEMO for over a week. If the bot's behavior looks promising, switch the mode pill to PAPER — the built-in shared paper account works out of the box, still no real money. Or add your own Alpaca key to trade your own paper account."
          : health?.demo_data_source === "live"
            ? health?.demo_data_provider === "alpaca"
              ? "Trading REAL-TIME market data (built-in Alpaca feed) with virtual money — the strategies make the same decisions they would live."
              : "Trading real market data (~15 min delayed) with virtual money — the strategies make the same decisions they would live."
            : health?.demo_data_source === "degraded"
              ? "Live market data is briefly unavailable — retrying. Still showing the last real prices; virtual money."
              : health?.demo_data_source === "simulated"
                ? "Live market data unavailable — running on simulated prices with virtual money. Decisions still use the real strategies."
                : "Virtual capital on a real-time market-data feed — P&L shown is from virtual fills. No setup needed."}
      </span>
      <button
        type="button"
        onClick={openSettings}
        style={pillBtn("var(--cyan)")}
        title="PAPER already works out of the box — add your own Alpaca key to trade your own paper account"
      >
        Add your own key
      </button>
      <button
        type="button"
        onClick={dismiss}
        style={pillBtn("var(--text-tertiary)")}
        aria-label="Dismiss reminder for 30 minutes"
        title="Hide for 30 minutes"
      >
        Dismiss
      </button>
    </div>
  );
}

function pillBtn(color: string): React.CSSProperties {
  return {
    padding: "3px 10px",
    background: "transparent",
    color,
    border: `1px solid ${color}`,
    fontSize: "var(--fs-xs)",
    letterSpacing: "0.08em",
    fontWeight: 600,
    fontFamily: "var(--font-mono)",
    borderRadius: "var(--r-sm)",
    textTransform: "uppercase",
    cursor: "pointer",
  };
}
