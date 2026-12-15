/**
 * DemoLiveStatus (P.45.G3 / plan D3) — a thin, persistent,
 * non-dismissible status strip shown only in DEMO mode.
 *
 * Unlike DemoReminderBanner (educational, dismissible for 30 min),
 * this is the operator's at-a-glance "is the bot alive and trading?"
 * pulse for a full day-long DEMO watch:
 *
 *   ● DEMO · live market data · 6 strategies armed · refreshed 16:52:10
 *
 * Driven by /api/health (`demo_data_source` + `engine.running`) and
 * /api/strategies (armed count). The "refreshed HH:MM:SS" advances
 * every poll and the dot pulses, so a frozen or dead app is obvious
 * without the operator having to dig.
 */
import { useHealth } from "../../lib/hooks/useHealth";
import { useMode } from "../../lib/hooks/useMode";
import { useStrategies } from "../../lib/hooks/useStrategies";
import { isScoredStrategyId } from "../../lib/strategy_catalog";

type DataSource =
  | "live"
  | "degraded"
  | "replay"
  | "simulated"
  | null
  | undefined;

type DataProvider = "alpaca" | "yfinance" | "synthetic" | null | undefined;

function sourceTone(
  src: DataSource,
  provider: DataProvider,
): { color: string; label: string } {
  switch (src) {
    case "live":
      // P.49 — distinguish the real-time Alpaca feed from the delayed
      // yfinance fallback so the operator knows which they're seeing.
      return {
        color: "var(--pos)",
        label:
          provider === "alpaca"
            ? "live data · Alpaca"
            : provider === "yfinance"
              ? "live data · yfinance (delayed)"
              : "live market data",
      };
    case "replay":
      return { color: "var(--pos)", label: "replay data" };
    case "degraded":
      return { color: "var(--amber)", label: "data degraded — retrying" };
    case "simulated":
      return { color: "var(--amber)", label: "simulated prices" };
    default:
      return { color: "var(--text-tertiary)", label: "connecting…" };
  }
}

// P.46.A.7 — format the age of the most recent real yfinance bar so
// the operator can see freshness at a glance.
function fmtBarAge(s: number | null | undefined): string {
  if (s === null || s === undefined) return "";
  if (s < 60) return `${s}s old`;
  if (s < 3600) return `${Math.floor(s / 60)}m old`;
  return `${(s / 3600).toFixed(1)}h old`;
}

function fmtClock(ms: number): string {
  if (!ms) return "—";
  const d = new Date(ms);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

export function DemoLiveStatus() {
  const { data: mode } = useMode();
  const { data: health } = useHealth();
  const strategiesQuery = useStrategies();

  if (mode?.current !== "DEMO") return null;

  const src = health?.demo_data_source as DataSource;
  const provider = health?.demo_data_provider as DataProvider;
  const running = health?.engine?.running ?? false;
  const tone = sourceTone(src, provider);
  // Engine stopped trumps the data source — that's the real "dead" state.
  const dotColor = running ? tone.color : "var(--neg)";

  const list = strategiesQuery.data?.strategies ?? [];
  // P.78.A4 — ONE shared definition of "armed" = enabled AND scored
  // (excludes the HELLO_WORLD smoke test + MOMENTUM_DEMO visual heartbeat),
  // matching /api/health/summary's strategies_armed so every surface agrees.
  const armed = list.filter(
    (s) => s.enabled && isScoredStrategyId(s.id),
  ).length;

  const refreshedAt = fmtClock(strategiesQuery.dataUpdatedAt);

  return (
    <div
      role="status"
      data-testid="demo-live-status"
      style={{
        display: "flex",
        alignItems: "center",
        // P.45.H — wrap on a narrow viewport instead of overflowing;
        // the segments flow onto a second line and "refreshed …"
        // (marginLeft:auto) trails to the row end.
        flexWrap: "wrap",
        columnGap: "var(--sp-2)",
        rowGap: 2,
        padding: "5px 12px",
        background: "var(--bg-panel-elevated)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        fontFamily: "var(--font-mono)",
        fontSize: "var(--fs-xs)",
        color: "var(--text-tertiary)",
        letterSpacing: "0.04em",
      }}
    >
      <span
        className="tra-live-dot"
        aria-hidden="true"
        style={{
          width: 8,
          height: 8,
          borderRadius: "50%",
          background: dotColor,
          flexShrink: 0,
          boxShadow: `0 0 6px ${dotColor}`,
        }}
      />
      <span
        style={{
          color: "var(--text-secondary)",
          fontWeight: 700,
          letterSpacing: "0.10em",
        }}
      >
        DEMO
      </span>
      <Sep />
      <span style={{ color: dotColor }}>
        {running ? tone.label : "engine stopped"}
      </span>
      {/* P.46.A.7 — show the age of the most recent REAL yfinance bar,
          not just the SDK tick time. So "live · 3m old" vs "degraded" */}
      {health?.most_recent_bar_age_s !== undefined &&
       health?.most_recent_bar_age_s !== null ? (
        <>
          <Sep />
          {/* P.63.C — turn the bar-age token amber when the feed is stale
              past ~2 bar intervals even though data_source still says "live"
              (a silently-frozen feed). Matches the backend feed_degraded
              threshold. */}
          <span
            data-testid="demo-bar-age"
            style={
              health.most_recent_bar_age_s > 600
                ? { color: "var(--amber)" }
                : undefined
            }
          >
            {fmtBarAge(health.most_recent_bar_age_s)}
          </span>
        </>
      ) : null}
      <Sep />
      <span data-testid="demo-live-armed">
        {armed} {armed === 1 ? "strategy" : "strategies"} armed
      </span>
      <span style={{ opacity: 0.8, marginLeft: "auto" }}>
        refreshed {refreshedAt}
      </span>
    </div>
  );
}

function Sep() {
  return <span style={{ opacity: 0.4 }}>·</span>;
}
